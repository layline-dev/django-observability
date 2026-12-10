"""Drive Django's real WSGI and ASGI handlers in the test process."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from asgiref.testing import ApplicationCommunicator
from django.core.asgi import get_asgi_application
from django.core.signals import request_finished, request_started
from django.core.wsgi import get_wsgi_application
from django.db import close_old_connections
from django.test import RequestFactory
from django.test.client import AsyncRequestFactory

from tests.project import views


@dataclass(frozen=True)
class Reply:
    status: int
    body: bytes


@contextmanager
def keeping_database_connections() -> Iterator[None]:
    """Stop the handlers closing the test database connection around a request.

    Django's own test client does the same, for the same reason: under test
    the connection is the one the test's transaction lives on.
    """
    request_started.disconnect(close_old_connections)
    request_finished.disconnect(close_old_connections)
    try:
        yield
    finally:
        request_started.connect(close_old_connections)
        request_finished.connect(close_old_connections)


def wsgi(method: str, path: str, **request: Any) -> Reply:
    """`request` takes what `RequestFactory.generic` does: data, headers..."""
    environ = RequestFactory().generic(method, path, **request).environ
    started: list[str] = []
    with keeping_database_connections():
        chunks = get_wsgi_application()(
            environ, lambda status, headers: started.append(status)
        )
        try:
            body = b"".join(chunks)
        finally:
            chunks.close()
    return Reply(int(started[0].split()[0]), body)


def asgi(method: str, path: str) -> Reply:
    with keeping_database_connections():
        return asyncio.run(_asgi(method, path))


async def _asgi(method: str, path: str) -> Reply:
    scope = AsyncRequestFactory().generic(method, path).scope
    communicator = ApplicationCommunicator(get_asgi_application(), scope)
    await communicator.send_input({"type": "http.request", "body": b""})
    start = await _next_message(communicator)
    body = b""
    while True:
        message = await _next_message(communicator)
        body += message.get("body", b"")
        if not message.get("more_body"):
            break
    await communicator.wait(timeout=5)
    return Reply(start["status"], body)


async def _next_message(communicator: ApplicationCommunicator) -> dict:
    """The application's next message, or its exception if it raised instead."""
    message = asyncio.ensure_future(communicator.output_queue.get())
    await asyncio.wait(
        {message, communicator.future}, timeout=5, return_when=asyncio.FIRST_COMPLETED
    )
    if message.done():
        return message.result()
    message.cancel()
    communicator.future.result()
    raise TimeoutError("The application sent nothing and did not finish.")


def asgi_disconnect_during_slow_view() -> None:
    """Request the slow view and disconnect while it is still awaiting."""
    with keeping_database_connections():
        asyncio.run(_asgi_disconnect())


async def _asgi_disconnect() -> None:
    views.slow_view_started.clear()
    scope = AsyncRequestFactory().get("/slow/").scope
    communicator = ApplicationCommunicator(get_asgi_application(), scope)
    await communicator.send_input({"type": "http.request", "body": b""})
    while not views.slow_view_started.is_set():
        await asyncio.sleep(0.01)
    await communicator.send_input({"type": "http.disconnect"})
    await communicator.wait(timeout=5)
