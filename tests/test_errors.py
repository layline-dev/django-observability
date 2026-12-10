import json
import logging

import pytest
import sentry_sdk
from django.apps import apps
from django.core.exceptions import ImproperlyConfigured
from sentry_sdk.integrations.django import DjangoIntegration
from sentry_sdk.integrations.logging import LoggingIntegration

from layline_observability import _errors, _ratelimit
from layline_observability._conf import get_settings
from layline_observability._ratelimit import RateLimitedLog
from layline_observability._redaction import MASK, Redactor
from tests import errors, fakes, handlers

PLANTED = {
    **fakes.SHAPED,
    "SHAPELESS": fakes.SHAPELESS,
    "under a key": "pw-under-a-key",
    "form password": "form-password-value",
    "json token": "json-token-value",
    "header": "header-key-value",
    "cookie": "session-cookie-value",
    "query token": "query-token-value",
    "oauth code": "oauth-code-value",
    "oauth state": "oauth-state-value",
    "extra key": "tenant-reference-value",
    "extra pattern": "shop_ab12cd34",
}
MARKERS = [
    "MARKER-LOG",
    "MARKER-SQL",
    "MARKER-LOCAL",
    "MARKER-CAUSE",
    "MARKER-EXCEPTION",
    "MARKER-BODY",
    "MARKER-HEADER",
    "MARKER-QUERY",
]
QUERY = (
    "/leak/?token=query-token-value&code=oauth-code-value"
    "&state=oauth-state-value&q=MARKER-QUERY"
)
HEADERS = {
    "HTTP_AUTHORIZATION": fakes.BEARER,
    "HTTP_X_API_KEY": "header-key-value",
    "HTTP_X_MARKER": "MARKER-HEADER",
    "HTTP_COOKIE": "sessionid=session-cookie-value; theme=dark",
}
JSON_BODY = {
    "password": "form-password-value",
    "profile": {"token": "json-token-value", "card": fakes.CARD},
    "tenant_ref": "tenant-reference-value",
    "coupon": "shop_ab12cd34",
    "note": "MARKER-BODY",
}


@pytest.fixture
def capture(settings):
    settings.FIELD_ENCRYPTION_KEY = fakes.SHAPELESS
    with errors.capturing(
        settings, REDACT_KEYS=["tenant_ref"], REDACT_PATTERNS=[r"shop_[a-z0-9]{8}"]
    ) as transport:
        yield transport


def leak(**request):
    with pytest.raises(ValueError, match="MARKER-EXCEPTION"):
        handlers.wsgi("POST", QUERY, **HEADERS, **request)


@pytest.fixture
def propagate(settings):
    """Let the view's exception escape, as it would reach a real server's log."""
    settings.DEBUG_PROPAGATE_EXCEPTIONS = True


@pytest.mark.django_db
@pytest.mark.parametrize(
    "body",
    [
        {"data": json.dumps(JSON_BODY), "content_type": "application/json"},
        {
            "data": "password=form-password-value&token=json-token-value"
            f"&card={fakes.CARD}&tenant_ref=tenant-reference-value"
            "&coupon=shop_ab12cd34&note=MARKER-BODY",
            "content_type": "application/x-www-form-urlencoded",
        },
    ],
    ids=["json", "form"],
)
def test_no_planted_secret_reaches_the_transport(capture, propagate, body):
    leak(**body)

    sent = capture.sent.decode()
    leaked = [name for name, secret in PLANTED.items() if secret in sent]
    assert leaked == []
    # Every place was captured, so the absences above mean "redacted".
    missing = [marker for marker in MARKERS if marker not in sent]
    assert missing == []


@pytest.mark.django_db
def test_one_unhandled_error_is_one_event_with_its_context_intact(capture, propagate):
    leak(data=json.dumps(JSON_BODY), content_type="application/json")

    assert capture.item_types == ["event"]
    [event] = capture.events
    assert event["release"] == "1.2.3"
    assert event["environment"] == "test"
    assert event["tags"] == {"service": "shop-api"}
    assert event["user"]["id"] == "customer-42"
    assert event["request"]["url"] == "http://testserver/leak/"
    assert event["request"]["method"] == "POST"
    assert event["request"]["data"]["note"] == "MARKER-BODY"
    assert event["request"]["data"]["password"] == MASK
    assert event["request"]["cookies"] == MASK

    cause, error = event["exception"]["values"]
    assert (cause["type"], error["type"]) == ("KeyError", "ValueError")
    assert (
        error["value"]
        == f"MARKER-EXCEPTION bad url postgres://{MASK}@db.internal:5432/shop"
    )
    frame = error["stacktrace"]["frames"][-1]
    assert frame["function"] == "charge"
    assert frame["context_line"].strip().startswith("raise ValueError(")
    assert frame["vars"]["marker_local"] == "'MARKER-LOCAL'"
    assert frame["vars"]["gateway"] == f"<Gateway key='{MASK}'>"

    crumbs = event["breadcrumbs"]["values"]
    assert any(crumb["category"] == "query" for crumb in crumbs)
    assert f"MARKER-LOG charging with token={MASK}" in [
        crumb.get("message") for crumb in crumbs
    ]


def test_handled_500_is_also_exactly_one_event(capture):
    assert handlers.wsgi("GET", "/boom/").status == 500

    assert [event["exception"]["values"][-1]["type"] for event in capture.events] == [
        "RuntimeError"
    ]
    assert capture.item_types == ["event"]


def test_error_level_log_record_becomes_an_event(capture):
    logging.getLogger("shop").error("payment failed with token=%s", fakes.SHAPELESS)

    [event] = capture.events
    assert event["logentry"]["formatted"] == f"payment failed with token={MASK}"
    assert fakes.SHAPELESS not in capture.sent.decode()


def test_logs_metrics_traces_and_sessions_are_off(capture):
    logging.getLogger("shop").info("an ordinary log line")
    sentry_sdk.logger.info("a structured log line")
    sentry_sdk.metrics.count("orders", 1)
    with sentry_sdk.start_span(name="work"):
        pass
    handlers.wsgi("GET", "/ok/")

    assert capture.item_types == []
    options = sentry_sdk.get_client().options
    assert options["traces_sample_rate"] is None
    assert options["auto_session_tracking"] is False


def test_redaction_failure_sends_a_minimal_event_never_the_raw_one(
    capture, monkeypatch, caplog
):
    def fail(self, event):
        raise TypeError("redaction bug")

    monkeypatch.setattr(Redactor, "redact", fail)

    try:
        raise ValueError(f"cannot connect to {fakes.DATABASE_URL}")
    except ValueError:
        sentry_sdk.capture_exception()

    [event] = capture.events
    assert event["exception"] == {"values": [{"type": "ValueError"}]}
    assert event["tags"] == {"service": "shop-api", "redaction": "failed"}
    assert event["release"] == "1.2.3"
    assert event["environment"] == "test"
    assert {"breadcrumbs", "request", "extra", "contexts", "user"}.isdisjoint(event)
    assert "hunter2" not in capture.sent.decode()
    assert "Redacting an error event failed" in caplog.text


def test_redaction_failure_on_a_log_event_sends_no_exception(capture, monkeypatch):
    def fail(self, event):
        raise TypeError("redaction bug")

    monkeypatch.setattr(Redactor, "redact", fail)

    logging.getLogger("shop").error("payment failed with token=%s", fakes.SHAPELESS)

    [event] = capture.events
    assert event["tags"] == {"service": "shop-api", "redaction": "failed"}
    assert {"exception", "logentry", "breadcrumbs"}.isdisjoint(event)
    assert fakes.SHAPELESS not in capture.sent.decode()


def test_event_goes_through_the_real_http_transport_redacted(settings, propagate):
    with errors.collector() as (dsn, received):
        settings.OBSERVABILITY = {
            "SERVICE": "shop-api",
            "ENVIRONMENT": "test",
            "RELEASE": "1.2.3",
            "ERRORS": {"DSN": dsn},
        }
        try:
            _errors.start_error_capture(get_settings())
            with pytest.raises(RuntimeError):
                handlers.wsgi("GET", f"/boom/?token={fakes.STRIPE_LIVE}")
            sentry_sdk.flush()
        finally:
            errors.stop()

    sent = b"\n".join(received)
    # Besides the event the SDK may post a report of counts, with no payload.
    assert sent.count(b'"type":"event"') == 1
    assert b"RuntimeError" in sent
    assert b"/boom/?token=" in sent
    assert fakes.STRIPE_LIVE.encode() not in sent


def test_sdk_options_pass_through_but_cannot_displace_ours(settings):
    with errors.capturing(settings, SDK_OPTIONS={"max_breadcrumbs": 7}):
        options = sentry_sdk.get_client().options

        assert options["max_breadcrumbs"] == 7
        assert options["release"] == "1.2.3"
        assert options["environment"] == "test"
        assert options["dsn"] == errors.DSN


def test_project_integrations_are_kept_beside_the_logging_setup(settings):
    theirs = LoggingIntegration(level=None, event_level=None)

    with errors.capturing(settings, SDK_OPTIONS={"integrations": [theirs]}):
        active = sentry_sdk.get_client().get_integration(LoggingIntegration)

        assert active is theirs


def test_django_spans_that_only_tracing_uses_are_off(capture):
    django = sentry_sdk.get_client().get_integration(DjangoIntegration)

    assert (django.signals_spans, django.cache_spans, django.middleware_spans) == (
        False,
        False,
        False,
    )


def test_project_django_integration_replaces_the_default(settings):
    theirs = DjangoIntegration(signals_spans=True)

    with errors.capturing(settings, SDK_OPTIONS={"integrations": [theirs]}):
        client = sentry_sdk.get_client()

        assert client.get_integration(DjangoIntegration) is theirs
        assert (
            client.get_integration(LoggingIntegration).__class__ is LoggingIntegration
        )


def test_starting_twice_is_a_no_op(capture, monkeypatch):
    ours = sentry_sdk.get_client()
    monkeypatch.setattr(sentry_sdk, "init", pytest.fail)

    _errors.start_error_capture(get_settings())

    assert sentry_sdk.get_client() is ours


def test_a_client_the_project_started_first_stops_startup(settings, monkeypatch):
    sentry_sdk.init(dsn=errors.DSN)
    theirs = sentry_sdk.get_client()
    monkeypatch.setattr(sentry_sdk, "init", pytest.fail)
    settings.OBSERVABILITY = {
        "SERVICE": "shop-api",
        "ENVIRONMENT": "test",
        "RELEASE": "1.2.3",
        "ERRORS": {"DSN": errors.DSN},
    }

    try:
        with pytest.raises(ImproperlyConfigured, match=r"sentry_sdk\.init"):
            apps.get_app_config("layline_observability").ready()

        assert sentry_sdk.get_client() is theirs
    finally:
        errors.stop()


def test_ready_starts_capture_when_a_dsn_is_set(settings):
    settings.OBSERVABILITY = {
        "SERVICE": "shop-api",
        "ENVIRONMENT": "test",
        "RELEASE": "1.2.3",
        "ERRORS": {"DSN": errors.DSN},
    }
    try:
        apps.get_app_config("layline_observability").ready()

        assert sentry_sdk.is_initialized()
        assert sentry_sdk.get_client().options["release"] == "1.2.3"
    finally:
        errors.stop()


def test_component_is_sent_as_a_tag_when_set(settings):
    with errors.capturing(settings, component="worker") as transport:
        logging.getLogger("shop").error("payment failed")

        assert transport.events[0]["tags"] == {
            "service": "shop-api",
            "component": "worker",
        }


def test_component_survives_a_redaction_failure(settings, monkeypatch):
    def fail(self, event):
        raise TypeError("redaction bug")

    monkeypatch.setattr(Redactor, "redact", fail)
    with errors.capturing(settings, component="worker") as transport:
        logging.getLogger("shop").error("payment failed")

        assert transport.events[0]["tags"] == {
            "service": "shop-api",
            "component": "worker",
            "redaction": "failed",
        }


def test_ready_starts_nothing_without_a_dsn():
    apps.get_app_config("layline_observability").ready()

    assert not sentry_sdk.is_initialized()


def test_client_replaced_later_is_reported_once_per_minute(
    capture, monkeypatch, caplog
):
    now = 1000.0
    monkeypatch.setattr(_ratelimit, "monotonic", lambda: now)
    fresh_log = RateLimitedLog(logging.getLogger("layline_observability"), interval=60)
    monkeypatch.setattr(_errors, "_replaced_client", fresh_log)
    ours = sentry_sdk.get_client()

    def replacement_reports():
        return [r for r in caplog.records if "replaced" in r.getMessage()]

    handlers.wsgi("GET", "/ok/")
    assert replacement_reports() == []

    sentry_sdk.init(dsn=errors.DSN)  # What project code would do.
    theirs = sentry_sdk.get_client()
    assert theirs is not ours
    monkeypatch.setattr(sentry_sdk, "init", pytest.fail)

    handlers.wsgi("GET", "/ok/")
    assert len(replacement_reports()) == 1
    assert replacement_reports()[0].levelno == logging.ERROR

    handlers.wsgi("GET", "/ok/")
    handlers.asgi("GET", "/ok/")
    now += 59
    handlers.wsgi("GET", "/ok/")
    assert len(replacement_reports()) == 1

    now += 1
    handlers.wsgi("GET", "/ok/")
    assert len(replacement_reports()) == 2
    # Detection only: the package neither restores its client nor starts another.
    assert sentry_sdk.get_client() is theirs


def test_requests_are_not_checked_when_error_capture_is_off(monkeypatch):
    monkeypatch.setattr(_errors, "verify_client", pytest.fail)

    assert handlers.wsgi("GET", "/ok/").status == 200
