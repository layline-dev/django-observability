import socket
from collections.abc import Callable, Iterator

import pytest
from prometheus_client import REGISTRY

from layline_observability import _runtime


@pytest.fixture
def free_port() -> Callable[[], int]:
    """Ask the kernel for loopback ports that are free right now."""

    def pick() -> int:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            return probe.getsockname()[1]

    return pick


@pytest.fixture(autouse=True)
def stop_metrics_listener() -> Iterator[None]:
    """Stop a listener a test started, so the next test starts from nothing."""
    yield
    running = _runtime._running
    if running is not None:
        running.server.shutdown()
        running.server.server_close()
        if running.registry is REGISTRY:
            REGISTRY.unregister(running.collector)
        _runtime._running = None
