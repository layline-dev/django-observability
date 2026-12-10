"""Fetch and parse a metrics listener's output over HTTP."""

import urllib.request
from collections import Counter

from prometheus_client.parser import text_string_to_metric_families

from tests.samples import SampleKey


def fetch(port: int, host: str = "127.0.0.1", timeout: float = 10) -> str:
    url = f"http://{host}:{port}/metrics"
    with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310
        return response.read().decode()


def parse(text: str) -> dict[SampleKey, float]:
    """Every sample by name and labels. Fails on a repeated family or series."""
    families = list(text_string_to_metric_families(text))
    repeated = [n for n, c in Counter(f.name for f in families).items() if c > 1]
    assert not repeated, f"families exposed more than once: {repeated}"
    parsed: dict[SampleKey, float] = {}
    for family in families:
        for sample in family.samples:
            key = (sample.name, tuple(sorted(sample.labels.items())))
            assert key not in parsed, f"series exposed more than once: {key}"
            parsed[key] = sample.value
    return parsed


def scrape(port: int, host: str = "127.0.0.1") -> dict[SampleKey, float]:
    return parse(fetch(port, host))
