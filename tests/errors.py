"""Start error capture in the test process and record what it would send."""

import gzip
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import sentry_sdk
from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import Transport

from layline_observability import _errors
from layline_observability._conf import get_settings

# Nothing listens on port 9 (discard); no test lets the SDK reach it anyway.
DSN = "http://public@127.0.0.1:9/1"


class RecordingTransport(Transport):
    """Keeps every envelope the SDK hands to its transport."""

    def __init__(self) -> None:
        super().__init__()
        self.envelopes: list[Envelope] = []

    def capture_envelope(self, envelope: Envelope) -> None:
        self.envelopes.append(envelope)

    def flush(self, timeout: float, callback: Any = None) -> None:
        pass

    def kill(self) -> None:
        pass

    def record_lost_event(self, *args: Any, **kwargs: Any) -> None:
        pass

    def is_healthy(self) -> bool:
        return True

    @property
    def sent(self) -> bytes:
        """Everything that would have gone over the wire, as serialized."""
        sentry_sdk.flush()
        return b"\n".join(envelope.serialize() for envelope in self.envelopes)

    @property
    def events(self) -> list[dict[str, Any]]:
        return [
            item.payload.json
            for envelope in self.envelopes
            for item in envelope.items
            if item.type == "event"
        ]

    @property
    def item_types(self) -> list[str]:
        sentry_sdk.flush()
        return [item.type for envelope in self.envelopes for item in envelope.items]


@contextmanager
def collector() -> Iterator[tuple[str, list[bytes]]]:
    """A stand-in error server on loopback. Yields its DSN and what it receives."""
    received: list[bytes] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            received.append(body)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://public@127.0.0.1:{server.server_port}/1", received
    finally:
        server.shutdown()
        server.server_close()


def replace_transport() -> RecordingTransport:
    client = sentry_sdk.get_client()
    client.transport.kill()
    recording = RecordingTransport()
    client.transport = recording
    return recording


def stop() -> None:
    """Return the process to the state before any client was started."""
    sentry_sdk.get_client().close()
    sentry_sdk.get_global_scope().set_client(None)
    for scope in (
        sentry_sdk.get_global_scope(),
        sentry_sdk.get_isolation_scope(),
        sentry_sdk.get_current_scope(),
    ):
        scope.clear()
    _errors._client = None


@contextmanager
def capturing(
    settings: Any, component: str | None = None, **errors: Any
) -> Iterator[RecordingTransport]:
    """Start the package's error capture as `ready()` would, then undo it."""
    settings.OBSERVABILITY = {
        "SERVICE": "shop-api",
        "COMPONENT": component,
        "ENVIRONMENT": "test",
        "RELEASE": "1.2.3",
        "ERRORS": {"DSN": DSN, **errors},
    }
    logging.getLogger("shop").setLevel(logging.INFO)
    try:
        _errors.start_error_capture(get_settings())
        yield replace_transport()
    finally:
        stop()
        logging.getLogger("shop").setLevel(logging.NOTSET)
