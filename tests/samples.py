"""Read metric samples the way a scrape would, and compare two readings."""

from collections.abc import Callable

from prometheus_client import REGISTRY, CollectorRegistry

type SampleKey = tuple[str, tuple[tuple[str, str], ...]]

HTTP_SAMPLES = (
    "http_server_requests_total",
    "http_server_request_duration_seconds_count",
    "http_server_streaming_responses_total",
)


def read(registry: CollectorRegistry = REGISTRY) -> dict[SampleKey, float]:
    """Every sample in the registry, keyed by name and sorted labels."""
    return {
        (sample.name, tuple(sorted(sample.labels.items()))): sample.value
        for family in registry.collect()
        for sample in family.samples
    }


def http_changes(action: Callable[[], object]) -> dict[SampleKey, float]:
    """Run the action and return how each HTTP sample moved because of it."""
    before = read()
    action()
    after = read()
    return {
        key: value - before.get(key, 0)
        for key, value in after.items()
        if key[0] in HTTP_SAMPLES and value != before.get(key, 0)
    }


def requests(method: str, status: str, view: str) -> SampleKey:
    labels = (("method", method), ("status", status), ("view", view))
    return ("http_server_requests_total", labels)


def duration(method: str) -> SampleKey:
    return ("http_server_request_duration_seconds_count", (("method", method),))


def streaming(view: str) -> SampleKey:
    return ("http_server_streaming_responses_total", (("view", view),))
