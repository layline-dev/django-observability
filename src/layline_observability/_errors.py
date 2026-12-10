"""Starts the process's one error client, and notices if it is replaced.

Imported only when error capture is configured, because it needs sentry-sdk,
which is installed by the optional ``errors`` extra.
"""

import logging
from typing import Any

import sentry_sdk
from django.core.exceptions import ImproperlyConfigured
from sentry_sdk.integrations.django import DjangoIntegration
from sentry_sdk.integrations.logging import (
    LoggingIntegration,
    ignore_logger_for_events,
)

from layline_observability._conf import Settings
from layline_observability._ratelimit import RateLimitedLog
from layline_observability._redaction import Redactor, collect_setting_secrets

_REDACTION_LOGGER = "layline_observability.redaction"
_redaction_failures = RateLimitedLog(logging.getLogger(_REDACTION_LOGGER), interval=60)
_replaced_client = RateLimitedLog(
    logging.getLogger("layline_observability"), interval=60
)

_client: sentry_sdk.client.BaseClient | None = None


def start_error_capture(settings: Settings) -> None:
    """Start the client, unless this package already started it.

    Refuses to start beside a client the project started itself: two clients
    would report every error twice, and the project's own would send events
    that never passed through redaction.
    """
    global _client
    if sentry_sdk.is_initialized():
        if sentry_sdk.get_client() is _client:
            return
        raise ImproperlyConfigured(
            "An error client is already active in this process, so "
            "layline_observability did not start its own. Remove the project's "
            "sentry_sdk.init() call: OBSERVABILITY['ERRORS'] configures the one "
            "client, and SDK_OPTIONS passes extra options to it."
        )

    project_options = dict(settings.errors.sdk_options)
    integrations = list(project_options.pop("integrations", ()))
    if not any(isinstance(item, LoggingIntegration) for item in integrations):
        # Log records become breadcrumbs, and errors become events. `level`
        # is None because that stream bypasses `before_send`.
        integrations.append(LoggingIntegration(level=None, event_level=logging.ERROR))
    if not any(isinstance(item, DjangoIntegration) for item in integrations):
        # These spans exist for tracing, which is off, and are built on every
        # request regardless. A project that turns tracing on passes its own.
        integrations.append(
            DjangoIntegration(
                signals_spans=False, cache_spans=False, middleware_spans=False
            )
        )
    # A record is written when redaction fails. As an event it would need
    # redacting too, fail again, and loop.
    ignore_logger_for_events(_REDACTION_LOGGER)

    sentry_sdk.init(
        **{
            # Off by default: none of these passes through `before_send`.
            "auto_session_tracking": False,
            "before_send_log": _drop,
            "before_send_metric": _drop,
            **project_options,
            "integrations": integrations,
            "dsn": settings.errors.dsn,
            "release": settings.release,
            "environment": settings.environment,
            "before_send": _BeforeSend(settings),
        }
    )
    sentry_sdk.get_global_scope().set_tags(_identity_tags(settings))
    _client = sentry_sdk.get_client()


def verify_client() -> None:
    """Report, at most once a minute, that another client has taken over.

    Project code that calls ``sentry_sdk.init()`` after startup cannot be
    stopped. It can be noticed: its events are not redacted.
    """
    if sentry_sdk.get_client() is not _client:
        _replaced_client.error(
            "The error client started by layline_observability has been "
            "replaced, so events are now sent without its redaction. Remove "
            "the other sentry_sdk.init() call."
        )


class _BeforeSend:
    """Redacts every event. An event it cannot redact is sent without details."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._redactor = Redactor(
            extra_keys=settings.errors.redact_keys,
            extra_patterns=settings.errors.redact_patterns,
            secret_values=collect_setting_secrets(),
        )

    def __call__(self, event: Any, hint: dict[str, Any]) -> Any:
        try:
            return self._redactor.redact(event)
        except Exception:
            # The SDK drops an event whose callback raises. Dropping hides
            # that anything went wrong, and the raw event must not be sent,
            # so what is sent says only that an error of this type happened.
            _redaction_failures.error(
                "Redacting an error event failed. It was sent without details.",
                exc_info=True,
            )
            return self._without_details(event, hint)

    def _without_details(self, event: Any, hint: dict[str, Any]) -> dict[str, Any]:
        minimal: dict[str, Any] = {
            "event_id": event.get("event_id"),
            "timestamp": event.get("timestamp"),
            "platform": "python",
            "level": "error",
            "release": self._settings.release,
            "environment": self._settings.environment,
            "tags": {**_identity_tags(self._settings), "redaction": "failed"},
        }
        exc_info = hint.get("exc_info")
        if exc_info is not None and exc_info[0] is not None:
            minimal["exception"] = {"values": [{"type": exc_info[0].__name__}]}
        return minimal


def _identity_tags(settings: Settings) -> dict[str, str]:
    tags = {"service": settings.service}
    if settings.component is not None:
        tags["component"] = settings.component
    return tags


def _drop(item: Any, hint: dict[str, Any]) -> None:
    """Send nothing. For telemetry that ``before_send`` never sees."""
