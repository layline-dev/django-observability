"""Real Gunicorn masters and workers serving the test project on loopback."""

import os
import signal
from pathlib import Path

import pytest

from tests import samples, servers
from tests.scrape import scrape

pytestmark = pytest.mark.process

WORKER_CLASSES = pytest.mark.parametrize(
    "worker_class", ["sync", "uvicorn_worker.UvicornWorker"]
)
BUILD_INFO = ("app_build_info", (("version", "1.2.3"),))
ORDERS = (("queue", "orders"),)
OK = samples.requests("GET", "200", "ok")


@pytest.fixture
def multiproc_dir(tmp_path):
    directory = tmp_path / "metrics"
    directory.mkdir()
    return directory


def tree(directory: Path) -> dict[str, bytes | None]:
    return {
        str(path.relative_to(directory)): path.read_bytes() if path.is_file() else None
        for path in directory.rglob("*")
    }


def empty(directory: Path) -> None:
    """What a start script does before the server starts."""
    for path in directory.iterdir():
        path.unlink()


def processes_holding_listener(port: int, pids: set[int]) -> set[int]:
    """Which of the processes have the socket listening on the port open."""
    address = f"0100007F:{port:04X}"
    inodes = {
        fields[9]
        for fields in map(str.split, Path("/proc/net/tcp").read_text().splitlines())
        if fields[1] == address and fields[3] == "0A"
    }
    assert len(inodes) == 1
    target = f"socket:[{inodes.pop()}]"
    return {
        pid
        for pid in pids
        for descriptor in Path(f"/proc/{pid}/fd").iterdir()
        if descriptor.is_symlink() and os.readlink(descriptor) == target
    }


@WORKER_CLASSES
def test_workers_are_aggregated_into_one_scrape(tmp_path, multiproc_dir, worker_class):
    with servers.gunicorn(tmp_path, multiproc_dir, worker_class=worker_class) as server:
        workers = server.worker_pids()
        for _ in range(40):
            assert server.get("/ok/") == (200, "ok")
        assert server.get("/boom/")[0] == 500
        assert server.get("/stream/") == (200, "one two three")

        scraped = scrape(server.metrics_port)  # Fails on a repeated family.

        assert scraped[OK] == 40
        assert scraped[samples.requests("GET", "500", "boom")] == 1
        assert scraped[samples.requests("GET", "200", "stream")] == 1
        assert scraped[samples.streaming("stream")] == 1
        timed = 40 + 1 + server.requests_sent["/pid/"]
        assert scraped[samples.duration("GET")] == timed
        top_bucket = (("le", "+Inf"), ("method", "GET"))
        assert scraped[("http_server_request_duration_seconds_bucket", top_bucket)] == (
            timed
        )
        assert [key for key in scraped if key[0] == "app_build_info"] == [BUILD_INFO]
        assert scraped[BUILD_INFO] == 1
        for family in (
            "app_queue_depth",
            "app_queue_oldest_age_seconds",
            "app_queue_collector_errors",
        ):
            assert [key for key in scraped if key[0] == family] == [(family, ORDERS)]

        everyone = workers | {server.process.pid}
        assert processes_holding_listener(server.metrics_port, everyone) == {
            server.process.pid
        }
        assert server.hook_log[0] == "when_ready"
        assert server.hook_log.count("post_fork") == 2
        assert not server.tripwire.exists()


def test_recycled_worker_keeps_its_counts(tmp_path, multiproc_dir):
    with servers.gunicorn(tmp_path, multiproc_dir) as server:
        before = server.worker_pids()
        for _ in range(20):
            server.get("/ok/")
        doomed = min(before)

        os.kill(doomed, signal.SIGTERM)
        servers.wait_until(
            lambda: "child_exit" in server.hook_log, what="child_exit to run"
        )
        servers.wait_until(
            lambda: int(server.get("/pid/")[1]) not in before,
            what="the replacement worker to answer",
        )
        for _ in range(20):
            server.get("/ok/")

        scraped = scrape(server.metrics_port)
        assert scraped[OK] == 40
        assert (
            scraped[samples.requests("GET", "200", "pid")]
            == (server.requests_sent["/pid/"])
        )
        assert scraped[BUILD_INFO] == 1


def test_full_restart_after_emptying_the_directory_starts_from_zero(
    tmp_path, multiproc_dir
):
    with servers.gunicorn(tmp_path, multiproc_dir) as server:
        for _ in range(10):
            server.get("/ok/")
        server.get("/not-found/")
        assert scrape(server.metrics_port)[OK] == 10
    assert server.process.returncode == 0
    assert tree(multiproc_dir) != {}

    empty(multiproc_dir)

    with servers.gunicorn(tmp_path, multiproc_dir, RELEASE="1.2.4") as server:
        for _ in range(3):
            server.get("/ok/")
        scraped = scrape(server.metrics_port)

        assert scraped[OK] == 3
        assert samples.requests("GET", "404", "not-found") not in scraped
        assert [key for key in scraped if key[0] == "app_build_info"] == [
            ("app_build_info", (("version", "1.2.4"),))
        ]


def assert_refused_to_start(server: servers.Server, reason: str) -> None:
    assert servers.exit_code_while_metrics_port_stays_closed(server) != 0
    assert "post_fork" not in server.hook_log
    assert "when_ready" not in server.hook_log
    assert reason in server.output


@pytest.mark.parametrize(
    "leftover",
    ["counter_41.db", "gauge_livesum_41.db", "notes.txt", ".hidden", "subdirectory/"],
)
def test_leftover_entry_stops_startup(tmp_path, multiproc_dir, leftover):
    if leftover.endswith("/"):
        (multiproc_dir / leftover).mkdir()
    else:
        (multiproc_dir / leftover).write_bytes(b"left over")
    before = tree(multiproc_dir)

    with servers.gunicorn(tmp_path, multiproc_dir, wait=False) as server:
        assert_refused_to_start(server, "must be empty when Gunicorn starts")

    assert tree(multiproc_dir) == before


def test_leftover_file_with_the_new_masters_pid_stops_startup(tmp_path, multiproc_dir):
    launcher = ["tests/project/launch_with_own_metric_file.py"]

    with servers.gunicorn(
        tmp_path, multiproc_dir, launcher=launcher, wait=False
    ) as server:
        assert_refused_to_start(server, "must be empty when Gunicorn starts")

    assert tree(multiproc_dir) == {f"counter_{server.process.pid}.db": b"left over"}


def test_missing_directory_stops_startup(tmp_path):
    missing = tmp_path / "never-created"

    with servers.gunicorn(tmp_path, missing, wait=False) as server:
        assert_refused_to_start(server, "is not a directory")

    assert not missing.exists()


def test_preload_app_stops_startup(tmp_path, multiproc_dir):
    with servers.gunicorn(
        tmp_path, multiproc_dir, wait=False, PRELOAD_APP="1"
    ) as server:
        assert_refused_to_start(server, "preload_app is on")

    # Recorded for the README: preloading this project wrote no metric file.
    assert tree(multiproc_dir) == {}


def test_master_without_a_settings_module_stops_startup(tmp_path, multiproc_dir):
    with servers.gunicorn(
        tmp_path, multiproc_dir, wait=False, DJANGO_SETTINGS_MODULE=""
    ) as server:
        assert_refused_to_start(server, "DJANGO_SETTINGS_MODULE is not set")

    assert tree(multiproc_dir) == {}
