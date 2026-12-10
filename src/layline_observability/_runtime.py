"""Assembles the scrape registry and owns the metrics listener of a process."""

import os
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from wsgiref.simple_server import WSGIServer

from django.core.exceptions import ImproperlyConfigured
from prometheus_client import REGISTRY, CollectorRegistry, start_http_server
from prometheus_client.multiprocess import MultiProcessCollector

from layline_observability._collectors import ServiceCollector
from layline_observability._conf import ListenAddress, Settings, resolve_queue_readers


@dataclass(frozen=True)
class _Configuration:
    """What a running listener was started with.

    Compared by equality, so the same bound method passed twice (two distinct
    objects that compare equal) counts as the same configuration.
    """

    release: str
    listen: ListenAddress
    queue_readers: Mapping[str, Callable[[], Any]]
    queue_read_timeout: float


@dataclass(frozen=True)
class _Running:
    configuration: _Configuration
    registry: CollectorRegistry
    collector: ServiceCollector
    server: WSGIServer


_lock = threading.Lock()
_running: _Running | None = None


def start_single_process(settings: Settings, listen: ListenAddress) -> None:
    """Serve the default registry, which the HTTP metrics already live in."""
    _start(settings, listen, lambda: REGISTRY)


def start_multiprocess(settings: Settings, listen: ListenAddress, path: str) -> None:
    """Serve the workers' metric files from this process, the server's master."""

    def aggregate_registry() -> CollectorRegistry:
        registry = CollectorRegistry()
        MultiProcessCollector(registry, path=path)
        return registry

    server = _start(settings, listen, aggregate_registry)
    if server is not None:
        # A forked worker inherits the listening socket but not the thread
        # that serves it. Left open there, it would keep the port bound, and
        # scrapes hanging, after the master is gone.
        os.register_at_fork(after_in_child=server.socket.close)


def _start(
    settings: Settings,
    listen: ListenAddress,
    make_registry: Callable[[], CollectorRegistry],
) -> WSGIServer | None:
    """Start the listener and return its server, or None if already running."""
    global _running
    # Everything that can be wrong with the configuration is found here,
    # before anything is registered.
    configuration = _Configuration(
        release=settings.release,
        listen=listen,
        queue_readers=resolve_queue_readers(settings.metrics),
        queue_read_timeout=settings.metrics.queue_read_timeout,
    )
    with _lock:
        if _running is not None:
            if _running.configuration != configuration:
                raise ImproperlyConfigured(
                    "The metrics listener is already running in this process "
                    "with a different configuration."
                )
            return None
        registry = make_registry()
        collector = ServiceCollector(
            configuration.release,
            configuration.queue_readers,
            configuration.queue_read_timeout,
        )
        # Registered before the listener opens, so no scrape can arrive and
        # find the build and queue families missing.
        registry.register(collector)
        try:
            server, _ = start_http_server(
                listen.port, addr=listen.host, registry=registry
            )
        except BaseException as error:
            registry.unregister(collector)
            error.add_note(
                "layline_observability could not bind its metrics listener to "
                f"{listen.host}:{listen.port}."
            )
            raise
        _running = _Running(configuration, registry, collector, server)
        return server
