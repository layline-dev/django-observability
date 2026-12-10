import concurrent.futures
import socket
import time

import pytest
from django.core.exceptions import ImproperlyConfigured
from prometheus_client import REGISTRY
from prometheus_client.core import GaugeMetricFamily

from layline_observability import _runtime
from layline_observability.metrics import QueueSnapshot, start_metrics_server
from tests import handlers, samples
from tests.scrape import scrape
from tests.test_collectors import BlockingReader

BASE = {"SERVICE": "shop-api", "ENVIRONMENT": "test", "RELEASE": "1.2.3"}
OUR_FAMILIES = {
    "app_build_info",
    "app_queue_depth",
    "app_queue_oldest_age_seconds",
    "app_queue_collector_errors",
}
BUILD_INFO = ("app_build_info", (("version", "1.2.3"),))
ORDERS = (("queue", "orders"),)


def configure(settings, port, **metrics):
    listen = f"127.0.0.1:{port}"
    settings.OBSERVABILITY = {**BASE, "METRICS": {"LISTEN": listen, **metrics}}


def our_families_in_registry():
    return OUR_FAMILIES.intersection(family.name for family in REGISTRY.collect())


class Warehouse:
    def read_orders(self):
        return QueueSnapshot(depth=3, oldest_age_seconds=12.5)


class ForeignCollector:
    """Somebody else's collector, with one family of its own choosing."""

    def __init__(self, family):
        self.family = family

    def describe(self):
        return [GaugeMetricFamily(self.family, "Not ours.")]

    def collect(self):
        return [GaugeMetricFamily(self.family, "Not ours.", value=7)]


@pytest.fixture
def foreign_collector():
    collector = ForeignCollector("warehouse_pallets")
    REGISTRY.register(collector)
    yield collector
    REGISTRY.unregister(collector)


def test_listener_serves_http_build_and_queue_metrics(settings, free_port):
    port = free_port()
    configure(settings, port, QUEUES={"orders": "tests.readers.read_orders"})

    start_metrics_server()
    handlers.wsgi("GET", "/ok/")
    scraped = scrape(port)

    assert scraped[BUILD_INFO] == 1
    assert scraped[("app_queue_depth", ORDERS)] == 3
    assert scraped[("app_queue_oldest_age_seconds", ORDERS)] == 12.5
    assert scraped[("app_queue_collector_errors", ORDERS)] == 0
    assert scraped[samples.requests("GET", "200", "ok")] >= 1
    assert scraped[samples.duration("GET")] >= 1


def test_listener_binds_the_ipv6_loopback_address(settings, free_port):
    try:
        with socket.socket(socket.AF_INET6) as probe:
            probe.bind(("::1", 0))
    except OSError:
        pytest.skip("This machine has no IPv6 loopback address.")
    port = free_port()
    settings.OBSERVABILITY = {**BASE, "METRICS": {"LISTEN": f"[::1]:{port}"}}

    start_metrics_server()

    assert scrape(port, host="[::1]")[BUILD_INFO] == 1
    with socket.socket() as ipv4:
        assert ipv4.connect_ex(("127.0.0.1", port)) != 0


def test_duration_buckets_are_the_contract(settings, free_port):
    port = free_port()
    configure(settings, port)
    start_metrics_server()
    handlers.wsgi("GET", "/ok/")

    bounds = sorted(
        float(dict(labels)["le"])
        for name, labels in scrape(port)
        if name == "http_server_request_duration_seconds_bucket"
        and ("method", "GET") in labels
    )

    assert bounds == [0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 16, float("inf")]


def test_no_listen_address_starts_nothing(settings, monkeypatch):
    settings.OBSERVABILITY = BASE
    monkeypatch.setattr(_runtime, "start_http_server", pytest.fail)

    start_metrics_server()

    assert our_families_in_registry() == set()


@pytest.mark.parametrize(
    "variable", ["PROMETHEUS_MULTIPROC_DIR", "prometheus_multiproc_dir"]
)
def test_refuses_to_start_in_multiprocess_mode(
    settings, free_port, monkeypatch, tmp_path, variable
):
    configure(settings, free_port())
    monkeypatch.setenv(variable, str(tmp_path))

    with pytest.raises(ImproperlyConfigured, match="layline_observability.gunicorn"):
        start_metrics_server()

    assert our_families_in_registry() == set()


@pytest.mark.parametrize(
    ("listen", "host"),
    [
        ("0.0.0.0:9101", "0.0.0.0"),  # noqa: S104
        ("10.0.0.5:9101", "10.0.0.5"),
        ("metrics.internal:9101", "metrics.internal"),
    ],
)
def test_non_loopback_bind_needs_the_flag(settings, monkeypatch, listen, host):
    """The server start is replaced: no test binds a non-loopback address."""
    binds = []

    def record_bind(port, addr, registry):
        binds.append((addr, port))
        return object(), object()

    monkeypatch.setattr(_runtime, "start_http_server", record_bind)
    monkeypatch.setattr(_runtime, "_running", None)

    settings.OBSERVABILITY = {**BASE, "METRICS": {"LISTEN": listen}}
    with pytest.raises(ImproperlyConfigured, match="layline_observability.E003"):
        start_metrics_server()
    assert binds == []

    metrics = {"LISTEN": listen, "ALLOW_NON_LOOPBACK": True}
    settings.OBSERVABILITY = {**BASE, "METRICS": metrics}
    start_metrics_server()
    assert binds == [(host, 9101)]
    REGISTRY.unregister(_runtime._running.collector)
    monkeypatch.setattr(_runtime, "_running", None)


def test_repeat_start_with_the_same_bound_method_is_a_no_op(settings, free_port):
    port = free_port()
    warehouse = Warehouse()
    assert warehouse.read_orders is not warehouse.read_orders

    configure(settings, port, QUEUES={"orders": warehouse.read_orders})
    start_metrics_server()
    first = _runtime._running
    configure(settings, port, QUEUES={"orders": warehouse.read_orders})
    start_metrics_server()

    assert _runtime._running is first
    assert scrape(port)[("app_queue_depth", ORDERS)] == 3


def test_repeat_start_with_different_configuration_is_refused(settings, free_port):
    port = free_port()
    configure(settings, port)
    start_metrics_server()

    settings.OBSERVABILITY = {
        **BASE,
        "RELEASE": "1.2.4",
        "METRICS": {"LISTEN": f"127.0.0.1:{port}"},
    }
    with pytest.raises(ImproperlyConfigured, match="already running"):
        start_metrics_server()

    assert scrape(port)[BUILD_INFO] == 1


def assert_start_left_nothing_behind(foreign_collector):
    assert _runtime._running is None
    assert our_families_in_registry() == set()
    assert samples.read()[("warehouse_pallets", ())] == 7


def assert_retry_serves_each_series_once(settings, port):
    configure(settings, port, QUEUES={"orders": "tests.readers.read_orders"})
    start_metrics_server()
    scraped = scrape(port)  # Fails on any repeated family or series.
    assert scraped[BUILD_INFO] == 1
    assert scraped[("app_queue_depth", ORDERS)] == 3
    assert scraped[("warehouse_pallets", ())] == 7


def test_failure_before_registration_can_be_retried(
    settings, free_port, foreign_collector
):
    port = free_port()
    configure(settings, port, QUEUES={"orders": "tests.readers.missing"})

    with pytest.raises(ImproperlyConfigured, match="layline_observability.E005"):
        start_metrics_server()

    assert_start_left_nothing_behind(foreign_collector)
    assert_retry_serves_each_series_once(settings, port)


def test_failure_at_registration_can_be_retried(settings, free_port, foreign_collector):
    port = free_port()
    squatter = ForeignCollector("app_queue_depth")
    REGISTRY.register(squatter)
    configure(settings, port, QUEUES={"orders": "tests.readers.read_orders"})

    try:
        with pytest.raises(ValueError, match="Duplicated timeseries"):
            start_metrics_server()
        assert _runtime._running is None
        assert our_families_in_registry() == {"app_queue_depth"}
        assert samples.read()[("app_queue_depth", ())] == 7
        assert samples.read()[("warehouse_pallets", ())] == 7
    finally:
        REGISTRY.unregister(squatter)

    assert_start_left_nothing_behind(foreign_collector)
    assert_retry_serves_each_series_once(settings, port)


def test_failure_after_registration_can_be_retried(
    settings, free_port, foreign_collector
):
    port = free_port()
    configure(settings, port, QUEUES={"orders": "tests.readers.read_orders"})

    with socket.socket() as occupier:
        occupier.bind(("127.0.0.1", port))
        occupier.listen()
        with pytest.raises(OSError, match="in use") as raised:
            start_metrics_server()
        assert raised.value.__notes__ == [
            f"layline_observability could not bind its metrics listener to "
            f"127.0.0.1:{port}."
        ]
        assert_start_left_nothing_behind(foreign_collector)

    assert_retry_serves_each_series_once(settings, port)


def test_starting_does_not_read_the_queue(settings, free_port):
    calls = []

    def reader():
        calls.append(1)
        return QueueSnapshot(depth=1, oldest_age_seconds=1.0)

    port = free_port()
    configure(settings, port, QUEUES={"orders": reader})

    start_metrics_server()
    assert calls == []

    scrape(port)
    assert calls == [1]


def test_hung_read_through_the_listener_with_concurrent_scrapes(settings, free_port):
    reader = BlockingReader()
    port = free_port()
    configure(settings, port, QUEUES={"orders": reader}, QUEUE_READ_TIMEOUT=0.3)
    start_metrics_server()

    started = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: scrape(port), range(6)))
    elapsed = time.monotonic() - started

    assert elapsed < 0.3 + 1.0
    for scraped in results:
        assert scraped[("app_queue_collector_errors", ORDERS)] == 1
        assert ("app_queue_depth", ORDERS) not in scraped
        assert scraped[BUILD_INFO] == 1
    assert reader.entries == 1
    assert reader.most_running == 1

    reader.release.set()
    reader.wait_until_idle()
    scraped = scrape(port)
    assert scraped[("app_queue_collector_errors", ORDERS)] == 0
    assert scraped[("app_queue_depth", ORDERS)] == 4
    assert reader.entries == 2
