"""Views for the test project: one per response shape the middleware handles."""

import asyncio
import logging
import os
import threading
from collections.abc import AsyncIterator, Iterator

import sentry_sdk
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseRedirect,
    StreamingHttpResponse,
)

from tests import fakes
from tests.project.models import Order

logger = logging.getLogger("shop")

# Set when the slow view has started waiting, so a test can disconnect then.
# A test in another process watches for the SLOW_VIEW_MARKER file instead.
slow_view_started = threading.Event()


def ok(request: HttpRequest) -> HttpResponse:
    return HttpResponse("ok")


async def async_ok(request: HttpRequest) -> HttpResponse:
    return HttpResponse("ok")


def redirect(request: HttpRequest) -> HttpResponse:
    return HttpResponseRedirect("/ok/")


def not_found(request: HttpRequest) -> HttpResponse:
    raise Http404


def boom(request: HttpRequest) -> HttpResponse:
    raise RuntimeError("view failed")


async def async_boom(request: HttpRequest) -> HttpResponse:
    raise RuntimeError("view failed")


def pid(request: HttpRequest) -> HttpResponse:
    return HttpResponse(str(os.getpid()))


async def slow(request: HttpRequest) -> HttpResponse:
    slow_view_started.set()
    marker = os.environ.get("SLOW_VIEW_MARKER")
    if marker:
        with open(marker, "w"):
            pass
    await asyncio.sleep(30)
    return HttpResponse("slow")


class CountingIterator:
    """A sync body that records how many chunks have been pulled from it."""

    pulled = 0

    def __iter__(self) -> Iterator[bytes]:
        for chunk in (b"one ", b"two ", b"three"):
            type(self).pulled += 1
            yield chunk


def stream(request: HttpRequest) -> StreamingHttpResponse:
    return StreamingHttpResponse(CountingIterator())


async def async_stream(request: HttpRequest) -> StreamingHttpResponse:
    async def body() -> AsyncIterator[bytes]:
        for chunk in (b"one ", b"two ", b"three"):
            yield chunk

    return StreamingHttpResponse(body())


def server_sent_events(request: HttpRequest) -> HttpResponse:
    return HttpResponse("data: hello\n\n", content_type="Text/Event-Stream")


class Gateway:
    """An object whose repr shows the credential it holds."""

    def __init__(self, key: str) -> None:
        self.key = key

    def __repr__(self) -> str:
        return f"<Gateway key={self.key!r}>"


def leak(request: HttpRequest) -> HttpResponse:
    """Fail with a secret in every place an error event collects data from.

    Each place also holds a harmless MARKER string, so a test can tell
    "captured and redacted" from "never captured".
    """
    sentry_sdk.set_user({"id": "customer-42"})

    logger.info("MARKER-LOG charging with token=%s", fakes.SHAPELESS)
    for name, secret in fakes.SHAPED.items():
        logger.info("MARKER-LOG %s is %s", name, secret)

    Order.objects.filter(reference=fakes.STRIPE_LIVE, note="MARKER-SQL").exists()

    nested = {"level": {"password": "pw-under-a-key", "values": [fakes.SHAPELESS]}}
    return charge(
        Gateway(fakes.STRIPE_LIVE), list(fakes.SHAPED.values()), nested, "MARKER-LOCAL"
    )


def charge(
    gateway: Gateway, shaped: list[str], nested: dict, marker_local: str
) -> HttpResponse:
    """Raise with the arguments, and so the secrets, as this frame's locals."""
    try:
        raise KeyError(f"MARKER-CAUSE no account for {fakes.AWS_KEY_ID}")
    except KeyError as cause:
        raise ValueError(f"MARKER-EXCEPTION bad url {fakes.DATABASE_URL}") from cause
