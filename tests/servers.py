"""Run the test project under real servers, on loopback ports chosen at runtime."""

import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parent.parent
STARTUP_SECONDS = 20


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def accepts_connections(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def wait_until(condition, *, seconds: float = STARTUP_SECONDS, what: str) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise TimeoutError(f"Timed out waiting for {what}.")
        time.sleep(0.05)


@dataclass
class Server:
    """A server process, the ports it was given and the files it writes."""

    process: subprocess.Popen
    http_port: int
    metrics_port: int
    directory: Path
    requests_sent: dict[str, int] = field(default_factory=dict)

    @property
    def output(self) -> str:
        return (self.directory / "output.log").read_text()

    @property
    def hook_log(self) -> list[str]:
        """Hook names in the order they ran, across all processes."""
        log = self.directory / "hooks.log"
        if not log.exists():
            return []
        return [line.split()[0] for line in log.read_text().splitlines()]

    @property
    def tripwire(self) -> Path:
        return self.directory / "database-connections.log"

    def get(self, path: str) -> tuple[int, str]:
        url = f"http://127.0.0.1:{self.http_port}{path}"
        self.requests_sent[path] = self.requests_sent.get(path, 0) + 1
        try:
            with urllib.request.urlopen(url, timeout=10) as response:  # noqa: S310
                return response.status, response.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode()

    def worker_pids(self, count: int = 2) -> set[int]:
        """Ask until `count` different workers have answered."""
        pids: set[int] = set()

        def enough() -> bool:
            pids.add(int(self.get("/pid/")[1]))
            return len(pids) >= count

        wait_until(enough, what=f"{count} workers to answer")
        return pids

    def stop(self) -> int:
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
        return self.process.wait(timeout=STARTUP_SECONDS)


def environment(directory: Path, metrics_port: int, **extra: str) -> dict[str, str]:
    kept = {
        name: value
        for name, value in os.environ.items()
        if name not in {"DJANGO_SETTINGS_MODULE", "PROMETHEUS_MULTIPROC_DIR"}
    }
    return {
        **kept,
        "PYTHONPATH": str(REPOSITORY),
        "DJANGO_SETTINGS_MODULE": "tests.project.settings",
        "METRICS_ADDR": f"127.0.0.1:{metrics_port}",
        "HOOK_LOG": str(directory / "hooks.log"),
        "TRIPWIRE_MARKER": str(directory / "database-connections.log"),
        "SLOW_VIEW_MARKER": str(directory / "slow-view-started"),
        **extra,
    }


def spawn(
    command: list[str], directory: Path, env: dict[str, str], ports: tuple[int, int]
) -> Server:
    with open(directory / "output.log", "ab") as output:
        process = subprocess.Popen(
            command, cwd=REPOSITORY, env=env, stdout=output, stderr=subprocess.STDOUT
        )
    return Server(process, ports[0], ports[1], directory)


def gunicorn_command(application: str) -> list[str]:
    conf = REPOSITORY / "tests" / "project" / "gunicorn_conf.py"
    return ["-c", str(conf), application]


@contextmanager
def gunicorn(
    directory: Path,
    multiproc_dir: Path,
    *,
    worker_class: str = "sync",
    launcher: list[str] | None = None,
    wait: bool = True,
    **extra_env: str,
) -> Iterator[Server]:
    """Start Gunicorn with two workers. `wait` blocks until both ports answer."""
    http_port, metrics_port = free_port(), free_port()
    application = (
        "tests.project.wsgi:application"
        if worker_class == "sync"
        else "tests.project.asgi:application"
    )
    env = environment(
        directory,
        metrics_port,
        PROMETHEUS_MULTIPROC_DIR=str(multiproc_dir),
        BIND=f"127.0.0.1:{http_port}",
        WORKER_CLASS=worker_class,
        **extra_env,
    )
    command = [sys.executable, *(launcher or ["-m", "gunicorn"])]
    server = spawn(
        [*command, *gunicorn_command(application)],
        directory,
        env,
        (http_port, metrics_port),
    )
    try:
        if wait:
            wait_for_ports(server)
        yield server
    finally:
        server.stop()


@contextmanager
def daphne(directory: Path, *, wait: bool = True, **extra_env: str) -> Iterator[Server]:
    http_port, metrics_port = free_port(), free_port()
    env = environment(directory, metrics_port, **extra_env)
    command = [sys.executable, "-m", "daphne", "-b", "127.0.0.1", "-p", str(http_port)]
    server = spawn(
        [*command, "tests.project.asgi_single:application"],
        directory,
        env,
        (http_port, metrics_port),
    )
    try:
        if wait:
            wait_for_ports(server)
        yield server
    finally:
        server.stop()


def wait_for_ports(server: Server) -> None:
    def ready() -> bool:
        if server.process.poll() is not None:
            raise RuntimeError(f"The server exited early:\n{server.output}")
        return accepts_connections(server.http_port) and accepts_connections(
            server.metrics_port
        )

    wait_until(ready, what="the server to accept connections")


def exit_code_while_metrics_port_stays_closed(server: Server) -> int:
    """Wait for the server to exit, failing if its metrics port ever opens."""
    deadline = time.monotonic() + STARTUP_SECONDS
    while server.process.poll() is None:
        assert not accepts_connections(server.metrics_port), server.output
        assert time.monotonic() < deadline, f"Still running:\n{server.output}"
        time.sleep(0.02)
    assert not accepts_connections(server.metrics_port)
    return server.process.returncode
