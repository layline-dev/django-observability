"""Collectors for the facts that are read at scrape time."""

import logging
import math
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from time import monotonic
from typing import Any

from prometheus_client.core import GaugeMetricFamily, Metric
from prometheus_client.registry import Collector

from layline_observability._ratelimit import RateLimitedLog

_logger = logging.getLogger("layline_observability")


@dataclass(frozen=True)
class QueueSnapshot:
    """What a queue reader returns: how much is waiting, and for how long.

    ``oldest_age_seconds`` is how long the oldest waiting item has waited, and
    is 0 for an empty queue.
    """

    depth: int
    oldest_age_seconds: float

    def __post_init__(self) -> None:
        depth, age = self.depth, self.oldest_age_seconds
        if isinstance(depth, bool) or not isinstance(depth, int) or depth < 0:
            raise ValueError("QueueSnapshot.depth must be an integer of 0 or more.")
        if (
            isinstance(age, bool)
            or not isinstance(age, (int, float))
            or not math.isfinite(age)
            or age < 0
        ):
            raise ValueError(
                "QueueSnapshot.oldest_age_seconds must be a finite number of 0 or more."
            )
        if depth == 0 and age != 0:
            raise ValueError(
                "QueueSnapshot.oldest_age_seconds must be 0 for an empty queue."
            )


class ServiceCollector(Collector):
    """Build identity and queue gauges, as one collector.

    One collector means one ``register()`` call, which either adds every
    family or none, so a failed start leaves nothing behind to clash with a
    retry.
    """

    def __init__(
        self,
        release: str,
        queue_readers: Mapping[str, Callable[[], Any]],
        queue_read_timeout: float,
    ) -> None:
        self._release = release
        self._queues = {
            name: _QueueRead(name, reader) for name, reader in queue_readers.items()
        }
        self._queue_read_timeout = queue_read_timeout

    def describe(self) -> Iterable[Metric]:
        """Name the families without reading any queue.

        Without this, a registry created with ``auto_describe=True`` (the
        default registry is) calls ``collect()`` during registration, which
        would run every queue reader, and its database query, at startup.
        """
        return self._families()

    def collect(self) -> Iterable[Metric]:
        families = self._families()
        families[0].add_metric([self._release], 1)
        if self._queues:
            depth, age, errors = families[1:]
            # Every read starts before any is awaited, so several stuck
            # queues cost one timeout between them, not one each.
            deadline = monotonic() + self._queue_read_timeout
            attempts = {name: queue.start() for name, queue in self._queues.items()}
            for name, attempt in attempts.items():
                snapshot = self._queues[name].finish(attempt, deadline)
                if snapshot is None:
                    errors.add_metric([name], 1)
                else:
                    depth.add_metric([name], snapshot.depth)
                    age.add_metric([name], snapshot.oldest_age_seconds)
                    errors.add_metric([name], 0)
        return families

    def _families(self) -> list[GaugeMetricFamily]:
        families = [
            GaugeMetricFamily(
                "app_build_info",
                "The release this process is running. Always 1.",
                labels=["version"],
            )
        ]
        if self._queues:
            families += [
                GaugeMetricFamily(
                    "app_queue_depth",
                    "Items waiting in the queue.",
                    labels=["queue"],
                ),
                GaugeMetricFamily(
                    "app_queue_oldest_age_seconds",
                    "How long the oldest waiting item has waited.",
                    labels=["queue"],
                ),
                GaugeMetricFamily(
                    "app_queue_collector_errors",
                    "1 if the last read of the queue failed or timed out, else 0.",
                    labels=["queue"],
                ),
            ]
        return families


class _Attempt:
    """One run of a queue reader on its own thread."""

    def __init__(self) -> None:
        self.finished = threading.Event()
        self.snapshot: QueueSnapshot | None = None
        self.failure: str | None = None


class _QueueRead:
    """Runs one queue's reader with a deadline, never twice at the same time.

    The reader runs on a thread of its own so a scrape can stop waiting for
    it. A reader that never returns therefore holds one thread, not one per
    scrape, and no scrape waits on it again until it has returned.
    """

    def __init__(self, name: str, reader: Callable[[], Any]) -> None:
        self._name = name
        self._reader = reader
        self._lock = threading.Lock()
        self._running = False
        self._failures = RateLimitedLog(_logger, interval=60)

    def start(self) -> _Attempt | None:
        """Start a read, or return None if the previous one has not returned."""
        with self._lock:
            if self._running:
                return None
            self._running = True
        attempt = _Attempt()
        threading.Thread(
            target=self._run,
            args=(attempt,),
            name=f"queue-read-{self._name}",
            daemon=True,
        ).start()
        return attempt

    def finish(self, attempt: _Attempt | None, deadline: float) -> QueueSnapshot | None:
        """Wait for the read until the deadline. None means it has no result."""
        if attempt is None:
            failure = "the previous read has not returned"
        elif not attempt.finished.wait(max(0.0, deadline - monotonic())):
            failure = "timed out"
        elif attempt.snapshot is not None:
            return attempt.snapshot
        else:
            failure = str(attempt.failure)
        # The exception's class only: its message can hold connection strings.
        self._failures.error("Reading queue %r failed: %s.", self._name, failure)
        return None

    def _run(self, attempt: _Attempt) -> None:
        try:
            snapshot = self._reader()
            if not isinstance(snapshot, QueueSnapshot):
                raise TypeError("A queue reader must return a QueueSnapshot.")
            attempt.snapshot = snapshot
        except Exception as error:
            attempt.failure = type(error).__name__
        finally:
            with self._lock:
                self._running = False
            attempt.finished.set()
