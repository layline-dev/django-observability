"""A real Daphne process serving the test project on loopback."""

import socket
import subprocess
import sys

import pytest

from tests import samples, servers
from tests.scrape import scrape

pytestmark = pytest.mark.process

DATABASE_READER = "tests.readers.read_orders_from_database"
ORDERS = (("queue", "orders"),)


def test_one_process_serves_requests_and_its_own_metrics(tmp_path):
    with servers.daphne(tmp_path) as server:
        for _ in range(5):
            assert server.get("/ok/") == (200, "ok")
        assert server.get("/async-stream/") == (200, "one two three")

        scraped = scrape(server.metrics_port)  # Fails on a repeated family.

        assert scraped[samples.requests("GET", "200", "ok")] == 5
        assert scraped[samples.duration("GET")] == 5
        assert scraped[samples.streaming("async-stream")] == 1
        assert scraped[("app_build_info", (("version", "1.2.3"),))] == 1
        assert scraped[("app_queue_depth", ORDERS)] == 3


def test_database_is_first_touched_by_a_scrape_not_by_startup(tmp_path):
    with servers.daphne(tmp_path, QUEUE_READER=DATABASE_READER) as server:
        server.get("/ok/")
        assert not server.tripwire.exists()

        scraped = scrape(server.metrics_port)

        assert scraped[("app_queue_depth", ORDERS)] == 3
        assert scraped[("app_queue_collector_errors", ORDERS)] == 0
        assert len(server.tripwire.read_text().splitlines()) == 1


def test_client_disconnect_is_not_counted(tmp_path):
    with servers.daphne(tmp_path) as server:
        started = tmp_path / "slow-view-started"
        with socket.create_connection(("127.0.0.1", server.http_port)) as client:
            client.sendall(b"GET /slow/ HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            servers.wait_until(started.exists, what="the slow view to start")
        # The next request is served only after the disconnect was handled.
        assert server.get("/ok/") == (200, "ok")

        scraped = scrape(server.metrics_port)

        assert [key for key in scraped if key[0] == "http_server_requests_total"] == [
            samples.requests("GET", "200", "ok")
        ]
        assert scraped[samples.duration("GET")] == 1


def test_manage_py_check_does_not_open_a_listener(tmp_path):
    with servers.daphne(tmp_path) as server:
        env = servers.environment(tmp_path, server.metrics_port)

        # Same settings and the same LISTEN address as the running server: a
        # second listener would fail to bind and fail the command.
        check = subprocess.run(
            [sys.executable, "-m", "django", "check"],
            cwd=servers.REPOSITORY,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

        assert check.returncode == 0, check.stderr
        assert "no issues" in check.stdout
        assert scrape(server.metrics_port)


def test_occupied_metrics_port_stops_startup(tmp_path):
    with socket.socket() as occupier:
        occupier.bind(("127.0.0.1", 0))
        occupier.listen()
        port = occupier.getsockname()[1]
        with servers.daphne(tmp_path, wait=False, METRICS_ADDR=f"127.0.0.1:{port}") as (
            server
        ):
            assert server.process.wait(timeout=servers.STARTUP_SECONDS) != 0

    assert "could not bind its metrics listener" in server.output
    assert not servers.accepts_connections(server.http_port)
