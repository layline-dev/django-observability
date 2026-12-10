"""Measure what the package adds to a request, a worker and a scrape.

    uv run python benchmarks/overhead.py in-process     # about 10 minutes
    uv run python benchmarks/overhead.py server         # about 4 minutes

`in-process` drives Django's real WSGI and ASGI handlers in a fresh process
per arm and reports per-request latency. `server` runs real Gunicorn with two
workers under a fixed request rate on loopback and reports latency, worker
memory and scrape cost. Both print the added cost against the baseline arm.

Numbers move with the machine and its load. Compare arms from one run only.
"""

import argparse
import asyncio
import json
import os
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections.abc import Callable
from http.client import HTTPConnection
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARMS = ("baseline", "metrics", "metrics-multiprocess", "errors")
RUNS = 5


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * fraction))]


def summarize(nanoseconds: list[int]) -> dict[str, float]:
    microseconds = [value / 1000 for value in nanoseconds]
    return {
        "p50": percentile(microseconds, 0.50),
        "p95": percentile(microseconds, 0.95),
        "p99": percentile(microseconds, 0.99),
    }


# In-process: one arm, one handler, one view. Run in a fresh process.


def measure_in_process(handler: str, view: str, requests: int) -> dict[str, float]:
    import project  # noqa: PLC0415 - sets up Django for the ARM in the environment
    from django.test import RequestFactory  # noqa: PLC0415
    from django.test.client import AsyncRequestFactory  # noqa: PLC0415

    # The trivial view is async under ASGI, so the measurement is of the
    # handler and middleware and not of Django's hop to a worker thread.
    paths = {"trivial": "/async/" if handler == "asgi" else "/", "work": "/work/"}
    path = paths[view]
    timings: list[int] = []
    clock = time.perf_counter_ns

    if handler == "wsgi":
        environ = RequestFactory().get(path).environ

        def start_response(status: str, headers: list[tuple[str, str]]) -> None:
            pass

        def call() -> None:
            body = project.application(dict(environ), start_response)
            b"".join(body)
            body.close()

        for _ in range(requests // 10):
            call()
        for _ in range(requests):
            started = clock()
            call()
            timings.append(clock() - started)
    else:
        scope = AsyncRequestFactory().get(path).scope

        async def send(message: dict[str, object]) -> None:
            pass

        async def request() -> None:
            body_sent = False

            async def receive() -> dict[str, object]:
                # The body once, then nothing: the client stays connected.
                nonlocal body_sent
                if body_sent:
                    await asyncio.Event().wait()
                body_sent = True
                return {"type": "http.request", "body": b"", "more_body": False}

            await project.asgi_application(dict(scope), receive, send)

        async def run() -> None:
            for _ in range(requests // 10):
                await request()
            for _ in range(requests):
                started = clock()
                await request()
                timings.append(clock() - started)

        asyncio.run(run())
    return summarize(timings)


def measure_client_check(calls: int) -> dict[str, float]:
    """The per-request comparison of the active error client, on its own."""
    import project  # noqa: F401, PLC0415 - starts error capture for the errors arm

    from layline_observability import _errors  # noqa: PLC0415

    batch = 1000
    clock = time.perf_counter_ns
    check = _errors.verify_client
    per_call = []
    for _ in range(calls // batch):
        started = clock()
        for _ in range(batch):
            check()
        per_call.append((clock() - started) // batch)
    return summarize(per_call)


def run_arm(arm: str, *arguments: str) -> dict[str, float]:
    """Run one measurement in a fresh process and return the median of RUNS."""
    environment = {**os.environ, "ARM": arm.removesuffix("-multiprocess")}
    environment.pop("PROMETHEUS_MULTIPROC_DIR", None)
    results = []
    for _ in range(RUNS):
        with tempfile.TemporaryDirectory() as directory:
            if arm.endswith("-multiprocess"):
                environment["PROMETHEUS_MULTIPROC_DIR"] = directory
            output = subprocess.run(  # noqa: S603
                [sys.executable, __file__, *arguments],
                env=environment,
                cwd=HERE,
                capture_output=True,
                text=True,
                check=True,
            ).stdout
        results.append(json.loads(output))
    return {key: statistics.median(run[key] for run in results) for key in results[0]}


def in_process(requests: int) -> None:
    for handler in ("wsgi", "asgi"):
        for view in ("trivial", "work"):
            print(f"\n{handler}, {view} view, {requests} requests x {RUNS} runs (us)")
            baseline = None
            for arm in ARMS:
                result = run_arm(arm, "_one", handler, view, str(requests))
                baseline = baseline or result
                added = {key: result[key] - baseline[key] for key in result}
                print(
                    f"  {arm:22} p50 {result['p50']:8.1f}  p99 {result['p99']:8.1f}"
                    f"   added p50 {added['p50']:7.1f}  p99 {added['p99']:7.1f}"
                )
    check = run_arm("errors", "_check", "1000000")
    print(
        f"\nerror client check alone (us per call): "
        f"p50 {check['p50']:.3f}  p99 {check['p99']:.3f}"
    )


# Server: real Gunicorn, two workers, fixed request rate.


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def wait_for(port: int) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.1)
    raise TimeoutError(f"Nothing accepted connections on port {port}.")


def fixed_rate_load(port: int, path: str, rate: int, seconds: int) -> list[int]:
    """Send `rate` requests a second over kept-alive connections.

    Each connection sends on its own fixed schedule. Latency is measured from
    the moment a request is actually sent.
    """
    connections = 8
    timings: list[int] = []
    lock = threading.Lock()

    def worker(offset: float) -> None:
        connection = HTTPConnection("127.0.0.1", port, timeout=10)
        interval = connections / rate
        mine = []
        start = time.monotonic() + offset
        for number in range(int(seconds / interval)):
            delay = start + number * interval - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            sent = time.perf_counter_ns()
            connection.request("GET", path)
            connection.getresponse().read()
            mine.append(time.perf_counter_ns() - sent)
        connection.close()
        with lock:
            timings.extend(mine)

    threads = [
        threading.Thread(target=worker, args=(index / rate,))
        for index in range(connections)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return timings


def worker_memory(master: int) -> float:
    """Mean proportional set size of the master's children, in MB."""
    children = Path(f"/proc/{master}/task/{master}/children").read_text().split()
    sizes = []
    for child in children:
        rollup = Path(f"/proc/{child}/smaps_rollup").read_text()
        pss = next(line for line in rollup.splitlines() if line.startswith("Pss:"))
        sizes.append(int(pss.split()[1]) / 1024)
    return statistics.mean(sizes)


def measure_server(arm: str, rate: int, seconds: int) -> dict[str, float]:
    port, metrics_port = free_port(), free_port()
    with tempfile.TemporaryDirectory() as directory:
        environment = {**os.environ, "ARM": arm}
        command = [sys.executable, "-m", "gunicorn", "--workers", "2"]
        command += ["--bind", f"127.0.0.1:{port}", "--keep-alive", "30"]
        command += ["--worker-class", "gthread", "--threads", "8"]
        if arm != "baseline":
            environment["PROMETHEUS_MULTIPROC_DIR"] = directory
            environment["METRICS_ADDR"] = f"127.0.0.1:{metrics_port}"
            command += ["--config", str(HERE / "gunicorn_conf.py")]
        server = subprocess.Popen(  # noqa: S603
            [*command, "project:application"],
            cwd=HERE,
            env=environment,
            stderr=subprocess.DEVNULL,
        )
        try:
            wait_for(port)
            fixed_rate_load(port, "/work/", rate, 10)
            result = summarize(fixed_rate_load(port, "/work/", rate, seconds))
            result["worker_pss_mb"] = worker_memory(server.pid)
            if arm != "baseline":
                scrapes = []
                url = f"http://127.0.0.1:{metrics_port}/metrics"
                for _ in range(20):
                    started = time.perf_counter_ns()
                    with urllib.request.urlopen(url, timeout=10) as response:  # noqa: S310
                        body = response.read()
                    scrapes.append(time.perf_counter_ns() - started)
                result["scrape_ms"] = statistics.median(scrapes) / 1e6
                result["scrape_bytes"] = len(body)
                result["scrape_series"] = sum(
                    1 for line in body.splitlines() if line and line[:1] != b"#"
                )
        finally:
            server.send_signal(signal.SIGTERM)
            server.wait(timeout=30)
    return result


def server(rate: int, seconds: int) -> None:
    print(f"Gunicorn, 2 workers, /work/, {rate} requests/s for {seconds} s")
    for arm in ("baseline", "metrics", "errors"):
        result = measure_server(arm, rate, seconds)
        print(
            f"  {arm:10} "
            + "  ".join(f"{key} {value:.2f}" for key, value in result.items())
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    everything = commands.add_parser("in-process")
    everything.add_argument("--requests", type=int, default=100_000)
    load = commands.add_parser("server")
    load.add_argument("--rate", type=int, default=200)
    load.add_argument("--seconds", type=int, default=60)
    one = commands.add_parser("_one")
    one.add_argument("handler")
    one.add_argument("view")
    one.add_argument("requests", type=int)
    check = commands.add_parser("_check")
    check.add_argument("calls", type=int)
    arguments = parser.parse_args()

    actions: dict[str, Callable[[], object]] = {
        "in-process": lambda: in_process(arguments.requests),
        "server": lambda: server(arguments.rate, arguments.seconds),
        "_one": lambda: print(
            json.dumps(
                measure_in_process(
                    arguments.handler, arguments.view, arguments.requests
                )
            )
        ),
        "_check": lambda: print(json.dumps(measure_client_check(arguments.calls))),
    }
    actions[arguments.command]()


if __name__ == "__main__":
    main()
