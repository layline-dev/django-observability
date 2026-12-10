"""The one HTTP instrumentation point."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from time import perf_counter
from typing import Any

from asgiref.sync import iscoroutinefunction, markcoroutinefunction
from django.http import HttpRequest
from django.http.response import HttpResponseBase
from prometheus_client import Counter, Histogram

from layline_observability._conf import get_settings
from layline_observability._ratelimit import RateLimitedLog

__all__ = ["MetricsMiddleware"]

_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"})
_DURATION_BUCKETS = (0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 16)

_requests = Counter(
    "http_server_requests",
    "HTTP requests answered, by method, response status and view.",
    ["method", "status", "view"],
)
_duration = Histogram(
    "http_server_request_duration_seconds",
    "Time from receiving a request to producing its non-streaming response.",
    ["method"],
    buckets=_DURATION_BUCKETS,
)
_streaming = Counter(
    "http_server_streaming_responses",
    "Streaming and server-sent-event responses started, by view.",
    ["view"],
)

type _GetResponse = Callable[
    [HttpRequest], HttpResponseBase | Awaitable[HttpResponseBase]
]

_logger = logging.getLogger("layline_observability")
_recording_failures = RateLimitedLog(_logger, interval=60)


class MetricsMiddleware:
    """Count every request once. List it first in ``MIDDLEWARE``, and only once."""

    sync_capable = True
    async_capable = True

    def __init__(self, get_response: _GetResponse) -> None:
        # Sync or async is decided once, below; each call path then knows
        # which of the two it holds.
        self.get_response: Callable[[HttpRequest], Any] = get_response
        self._is_async = iscoroutinefunction(get_response)
        if self._is_async:
            markcoroutinefunction(self)
        self._verify_error_client = _error_client_check()

    def __call__(
        self, request: HttpRequest
    ) -> HttpResponseBase | Awaitable[HttpResponseBase]:
        if self._is_async:
            return self.__acall__(request)
        started = perf_counter()
        try:
            response: HttpResponseBase = self.get_response(request)
        except Exception:
            self._finish(request, None, started)
            raise
        self._finish(request, response, started)
        return response

    async def __acall__(self, request: HttpRequest) -> HttpResponseBase:
        started = perf_counter()
        try:
            response: HttpResponseBase = await self.get_response(request)
        except asyncio.CancelledError:
            # The client went away. That is not a server error, so it is
            # neither counted nor timed. Kept as its own branch so widening
            # the handler below can never start counting disconnects as 500s.
            raise
        except Exception:
            self._finish(request, None, started)
            raise
        self._finish(request, response, started)
        return response

    def _finish(
        self, request: HttpRequest, response: HttpResponseBase | None, started: float
    ) -> None:
        """Record one request. ``response`` is None if the view chain raised.

        Never raises: a fault here must not replace the response or the
        exception the request actually produced.
        """
        try:
            _record(request, response, started)
            if self._verify_error_client is not None:
                self._verify_error_client()
        except Exception:
            _recording_failures.error(
                "Recording request metrics failed.", exc_info=True
            )


def _error_client_check() -> Callable[[], None] | None:
    """The per-request check on the error client, if error capture is on."""
    if get_settings().errors.dsn is None:
        return None
    # Imported here because it needs sentry-sdk, an optional extra.
    from layline_observability import _errors  # noqa: PLC0415

    return _errors.verify_client


def _record(
    request: HttpRequest, response: HttpResponseBase | None, started: float
) -> None:
    method = (request.method or "").upper()
    if method not in _METHODS:
        method = "OTHER"
    match = request.resolver_match
    view = match.view_name if match is not None else "unmatched"
    status = "500" if response is None else str(response.status_code)
    _requests.labels(method, status, view).inc()
    if response is not None and _is_stream(response):
        _streaming.labels(view).inc()
    else:
        _duration.labels(method).observe(perf_counter() - started)


def _is_stream(response: HttpResponseBase) -> bool:
    content_type = response.get("Content-Type", "")
    return response.streaming or content_type.lower().startswith("text/event-stream")
