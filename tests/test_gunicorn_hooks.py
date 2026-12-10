import socket
from types import SimpleNamespace

import pytest
from django.conf import settings as django_settings
from django.core.exceptions import ImproperlyConfigured
from django.utils.functional import empty

from layline_observability.gunicorn import child_exit, when_ready
from tests.scrape import scrape

BASE = {"SERVICE": "shop-api", "ENVIRONMENT": "test", "RELEASE": "1.2.3"}


def arbiter(preload_app=False):
    return SimpleNamespace(cfg=SimpleNamespace(preload_app=preload_app))


def listener_is_bound(port):
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


def tree(directory):
    """Every path under the directory with its content, to prove nothing changed."""
    return {
        str(path.relative_to(directory)): path.read_bytes() if path.is_file() else None
        for path in directory.rglob("*")
    }


@pytest.fixture
def port(settings, free_port):
    port = free_port()
    settings.OBSERVABILITY = {
        **BASE,
        "METRICS": {
            "LISTEN": f"127.0.0.1:{port}",
            "QUEUES": {"orders": "tests.readers.read_orders"},
        },
    }
    return port


@pytest.fixture
def directory(tmp_path, monkeypatch):
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))
    return tmp_path


def test_when_ready_serves_master_metrics_from_an_empty_directory(port, directory):
    when_ready(arbiter())

    assert scrape(port) == {
        ("app_build_info", (("version", "1.2.3"),)): 1,
        ("app_queue_depth", (("queue", "orders"),)): 3,
        ("app_queue_oldest_age_seconds", (("queue", "orders"),)): 12.5,
        ("app_queue_collector_errors", (("queue", "orders"),)): 0,
    }
    assert tree(directory) == {}


def test_when_ready_twice_keeps_the_one_listener(port, directory):
    when_ready(arbiter())
    when_ready(arbiter())

    assert scrape(port)[("app_build_info", (("version", "1.2.3"),))] == 1


def test_when_ready_does_nothing_without_a_listen_address(settings, directory):
    settings.OBSERVABILITY = BASE
    (directory / "counter_41.db").write_bytes(b"left over")

    when_ready(arbiter(preload_app=True))


def test_when_ready_needs_the_multiprocess_directory_variable(port, monkeypatch):
    monkeypatch.delenv("PROMETHEUS_MULTIPROC_DIR", raising=False)

    with pytest.raises(ImproperlyConfigured, match="PROMETHEUS_MULTIPROC_DIR"):
        when_ready(arbiter())

    assert not listener_is_bound(port)


def test_when_ready_rejects_preload_app(port, directory):
    with pytest.raises(ImproperlyConfigured, match="preload_app"):
        when_ready(arbiter(preload_app=True))

    assert not listener_is_bound(port)


@pytest.mark.parametrize(
    "leftover",
    ["counter_41.db", "gauge_livesum_41.db", "notes.txt", ".hidden", "subdirectory/"],
)
def test_when_ready_rejects_a_directory_with_any_entry(port, directory, leftover):
    if leftover.endswith("/"):
        (directory / leftover).mkdir()
    else:
        (directory / leftover).write_bytes(b"left over")
    before = tree(directory)

    with pytest.raises(ImproperlyConfigured, match="must be empty") as raised:
        when_ready(arbiter())

    assert leftover.rstrip("/") in str(raised.value)
    assert not listener_is_bound(port)
    assert tree(directory) == before


def test_when_ready_rejects_a_missing_directory(port, directory, monkeypatch):
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(directory / "missing"))

    with pytest.raises(ImproperlyConfigured, match="is not a directory"):
        when_ready(arbiter())

    assert not listener_is_bound(port)
    assert tree(directory) == {}


def test_when_ready_rejects_a_file_in_place_of_the_directory(
    port, directory, monkeypatch
):
    (directory / "file").write_bytes(b"not a directory")
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(directory / "file"))

    with pytest.raises(ImproperlyConfigured, match="is not a directory"):
        when_ready(arbiter())

    assert not listener_is_bound(port)


def test_when_ready_explains_a_missing_settings_module(monkeypatch):
    monkeypatch.setattr(django_settings, "_wrapped", empty)
    monkeypatch.delenv("DJANGO_SETTINGS_MODULE", raising=False)

    with pytest.raises(ImproperlyConfigured, match="Gunicorn master") as raised:
        when_ready(arbiter())

    assert "raw_env" in str(raised.value)


def test_child_exit_removes_only_the_dead_workers_live_gauges(directory):
    for name in (
        "gauge_livesum_41.db",
        "gauge_liveall_41.db",
        "counter_41.db",
        "histogram_41.db",
        "gauge_livesum_42.db",
    ):
        (directory / name).write_bytes(b"")

    child_exit(arbiter(), SimpleNamespace(pid=41))

    assert sorted(tree(directory)) == [
        "counter_41.db",
        "gauge_livesum_42.db",
        "histogram_41.db",
    ]


def test_child_exit_does_nothing_outside_multiprocess_mode(monkeypatch):
    monkeypatch.delenv("PROMETHEUS_MULTIPROC_DIR", raising=False)

    child_exit(arbiter(), SimpleNamespace(pid=41))
