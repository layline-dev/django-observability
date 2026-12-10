import logging
import threading
import time

import pytest
from prometheus_client import CollectorRegistry

from layline_observability._collectors import ServiceCollector
from layline_observability.metrics import QueueSnapshot
from tests import samples

TIMEOUT = 0.3


def scrape(collector):
    registry = CollectorRegistry()
    registry.register(collector)
    return samples.read(registry)


def queue_samples(queue, *, depth=None, age=None, errors):
    label = (("queue", queue),)
    expected = {("app_queue_collector_errors", label): errors}
    if depth is not None:
        expected[("app_queue_depth", label)] = depth
        expected[("app_queue_oldest_age_seconds", label)] = age
    return expected


BUILD_INFO = {("app_build_info", (("version", "1.2.3"),)): 1}


class BlockingReader:
    """Blocks until released, counting entries and how many ran at once."""

    def __init__(self):
        self.release = threading.Event()
        self.entries = 0
        self.running = 0
        self.most_running = 0
        self._lock = threading.Lock()

    def __call__(self):
        with self._lock:
            self.entries += 1
            self.running += 1
            self.most_running = max(self.most_running, self.running)
        try:
            self.release.wait(timeout=30)
            return QueueSnapshot(depth=4, oldest_age_seconds=9.0)
        finally:
            with self._lock:
                self.running -= 1

    def wait_until_idle(self):
        deadline = time.monotonic() + 5
        while self.running and time.monotonic() < deadline:
            time.sleep(0.01)
        assert self.running == 0


@pytest.mark.parametrize(
    ("depth", "age"),
    [(0, 0), (0, 0.0), (1, 0.0), (3, 12.5), (10**9, 86400)],
)
def test_snapshot_accepts_real_queue_states(depth, age):
    snapshot = QueueSnapshot(depth=depth, oldest_age_seconds=age)

    assert (snapshot.depth, snapshot.oldest_age_seconds) == (depth, age)


@pytest.mark.parametrize(
    ("depth", "age"),
    [
        (-1, 0),
        (1.5, 1),
        (True, 1),
        ("3", 1),
        (1, -0.1),
        (1, float("nan")),
        (1, float("inf")),
        (1, "1"),
        (1, True),
        (0, 5.0),
    ],
)
def test_snapshot_rejects_impossible_queue_states(depth, age):
    with pytest.raises(ValueError, match="QueueSnapshot"):
        QueueSnapshot(depth=depth, oldest_age_seconds=age)


def test_build_info_alone_when_no_queues_are_configured():
    assert scrape(ServiceCollector("1.2.3", {}, TIMEOUT)) == BUILD_INFO


def test_successful_read_reports_depth_age_and_no_error():
    readers = {
        "orders": lambda: QueueSnapshot(depth=3, oldest_age_seconds=12.5),
        "emails": lambda: QueueSnapshot(depth=0, oldest_age_seconds=0),
    }

    assert scrape(ServiceCollector("1.2.3", readers, TIMEOUT)) == {
        **BUILD_INFO,
        **queue_samples("orders", depth=3, age=12.5, errors=0),
        **queue_samples("emails", depth=0, age=0, errors=0),
    }


def fail():
    raise RuntimeError("could not connect to db password=hunter2")


@pytest.mark.parametrize("reader", [fail, lambda: {"depth": 3}, lambda: None])
def test_failed_read_reports_only_the_error(reader, caplog):
    readers = {
        "orders": reader,
        "emails": lambda: QueueSnapshot(depth=1, oldest_age_seconds=2.0),
    }

    assert scrape(ServiceCollector("1.2.3", readers, TIMEOUT)) == {
        **BUILD_INFO,
        **queue_samples("orders", errors=1),
        **queue_samples("emails", depth=1, age=2.0, errors=0),
    }


def test_failure_log_names_the_exception_class_but_not_its_message(caplog):
    collector = ServiceCollector("1.2.3", {"orders": fail}, TIMEOUT)

    scrape(collector)
    scrape(collector)

    assert [record.getMessage() for record in caplog.records] == [
        "Reading queue 'orders' failed: RuntimeError."
    ]
    assert caplog.records[0].levelno == logging.ERROR
    assert not caplog.records[0].exc_info
    assert "hunter2" not in caplog.text


def test_registering_on_an_auto_describing_registry_does_not_read_the_queue():
    calls = []

    def reader():
        calls.append(1)
        return QueueSnapshot(depth=1, oldest_age_seconds=1.0)

    registry = CollectorRegistry(auto_describe=True)
    registry.register(ServiceCollector("1.2.3", {"orders": reader}, TIMEOUT))

    assert calls == []
    with pytest.raises(ValueError, match="Duplicated timeseries"):
        registry.register(ServiceCollector("1.2.3", {"orders": reader}, TIMEOUT))
    assert calls == []


def test_hung_read_costs_one_deadline_and_never_runs_twice_at_once():
    reader = BlockingReader()
    collector = ServiceCollector("1.2.3", {"orders": reader}, TIMEOUT)
    registry = CollectorRegistry()
    registry.register(collector)
    hung = {**BUILD_INFO, **queue_samples("orders", errors=1)}

    started = time.monotonic()
    assert samples.read(registry) == hung
    first_scrape = time.monotonic() - started
    assert TIMEOUT <= first_scrape < TIMEOUT + 0.5

    for _ in range(5):
        started = time.monotonic()
        assert samples.read(registry) == hung
        assert time.monotonic() - started < 0.1

    assert reader.entries == 1
    assert reader.most_running == 1

    reader.release.set()
    reader.wait_until_idle()

    assert samples.read(registry) == {
        **BUILD_INFO,
        **queue_samples("orders", depth=4, age=9.0, errors=0),
    }
    assert reader.entries == 2
    assert reader.most_running == 1


def test_hung_queues_share_one_deadline():
    readers = {name: BlockingReader() for name in ("a", "b", "c")}
    collector = ServiceCollector("1.2.3", readers, TIMEOUT)

    started = time.monotonic()
    scraped = scrape(collector)
    elapsed = time.monotonic() - started

    assert elapsed < TIMEOUT + 0.5
    for name in readers:
        assert scraped[("app_queue_collector_errors", (("queue", name),))] == 1
    for reader in readers.values():
        reader.release.set()
        reader.wait_until_idle()


def test_one_hung_queue_does_not_hide_a_healthy_one():
    hung = BlockingReader()
    readers = {
        "hung": hung,
        "healthy": lambda: QueueSnapshot(depth=2, oldest_age_seconds=1.0),
    }

    assert scrape(ServiceCollector("1.2.3", readers, TIMEOUT)) == {
        **BUILD_INFO,
        **queue_samples("hung", errors=1),
        **queue_samples("healthy", depth=2, age=1.0, errors=0),
    }
    hung.release.set()
    hung.wait_until_idle()
