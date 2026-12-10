"""Logging for faults that would otherwise repeat on every request or scrape."""

import logging
import threading
from time import monotonic


class RateLimitedLog:
    """Writes at most one error record per interval and drops the rest."""

    def __init__(self, logger: logging.Logger, *, interval: float) -> None:
        self._logger = logger
        self._interval = interval
        self._lock = threading.Lock()
        self._silent_until = float("-inf")

    def error(self, message: str, *args: object, exc_info: bool = False) -> None:
        now = monotonic()
        with self._lock:
            if now < self._silent_until:
                return
            self._silent_until = now + self._interval
        self._logger.error(message, *args, exc_info=exc_info)
