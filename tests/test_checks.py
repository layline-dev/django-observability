import pytest
from django.apps import apps
from django.core import checks
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.db.backends.base.base import BaseDatabaseWrapper

from layline_observability import _checks

OURS = "layline_observability.middleware.MetricsMiddleware"
OTHER = "django.middleware.common.CommonMiddleware"
BASE = {"SERVICE": "shop-api", "ENVIRONMENT": "test", "RELEASE": "1.2.3"}
DSN = "https://public@errors.example.com/1"


def run_checks():
    """Our messages from Django's whole check run, as (id, level name)."""
    return sorted(
        (message.id, type(message).__name__)
        for message in checks.run_checks()
        if message.id.startswith("layline_observability.")
    )


def test_valid_project_has_no_messages():
    assert run_checks() == []


def test_checks_are_registered_by_the_app_config():
    registered = checks.registry.registry.get_checks()

    assert set(_checks.ALL_CHECKS) <= set(registered)


@pytest.mark.parametrize(
    ("block", "middleware", "expected"),
    [
        (None, [OURS], "E001"),
        ({**BASE, "RELEASE": "unknown"}, [OURS], "E001"),
        ({**BASE, "METRICS": {"LISTEN": "10.0.0.5:9101"}}, [OURS], "E003"),
        ({**BASE, "ERRORS": {"SDK_OPTIONS": {"dsn": "x"}}}, [OURS], "E004"),
        ({**BASE, "METRICS": {"QUEUES": {"not a token": print}}}, [OURS], "E005"),
        ({**BASE, "ERRORS": {"DSN": DSN}}, [], "E006"),
    ],
)
def test_settings_problems_are_errors_under_their_ids(
    settings, block, middleware, expected
):
    settings.OBSERVABILITY = block
    settings.MIDDLEWARE = middleware

    assert run_checks() == [(f"layline_observability.{expected}", "Error")]


def test_every_unimportable_queue_reader_is_e005(settings):
    settings.OBSERVABILITY = {
        **BASE,
        "METRICS": {
            "QUEUES": {
                "orders": "tests.readers.read_orders",
                "emails": "tests.readers.missing",
                "refunds": "no_such_module.read",
            }
        },
    }

    messages = [m for m in checks.run_checks() if m.id == "layline_observability.E005"]

    assert len(messages) == 2
    assert "tests.readers.missing" in messages[0].msg
    assert "no_such_module.read" in messages[1].msg


@pytest.mark.parametrize(
    ("middleware", "expected"),
    [
        ([OURS], []),
        ([], []),
        ([OURS, OTHER], []),
        ([OTHER, OURS], [("layline_observability.W001", "Warning")]),
        ([OURS, OTHER, OURS], [("layline_observability.E002", "Error")]),
        (
            [OTHER, OURS, OURS],
            [
                ("layline_observability.E002", "Error"),
                ("layline_observability.W001", "Warning"),
            ],
        ),
        (
            [
                OURS,
                "django_prometheus.middleware.PrometheusBeforeMiddleware",
                "django_prometheus.middleware.PrometheusAfterMiddleware",
            ],
            [("layline_observability.W002", "Warning")],
        ),
    ],
)
def test_middleware_checks(settings, middleware, expected):
    settings.MIDDLEWARE = middleware

    assert run_checks() == expected


def test_checks_never_open_a_database_connection(settings, monkeypatch):
    attempts = []

    def tripwire(self):
        attempts.append(self.alias)
        raise AssertionError("A system check tried to open a database connection.")

    monkeypatch.setattr(BaseDatabaseWrapper, "ensure_connection", tripwire)
    monkeypatch.setattr(BaseDatabaseWrapper, "connect", tripwire)
    settings.OBSERVABILITY = {
        **BASE,
        "METRICS": {
            "LISTEN": "127.0.0.1:9101",
            "QUEUES": {"orders": "tests.readers.read_orders"},
        },
        "ERRORS": {"DSN": DSN},
    }

    for check in _checks.ALL_CHECKS:
        assert check(app_configs=None) == []
    call_command("check")

    assert attempts == []


def test_ready_enforces_the_settings_without_a_check_run(settings):
    settings.OBSERVABILITY = {**BASE, "RELEASE": ""}

    with pytest.raises(ImproperlyConfigured, match="layline_observability.E001"):
        apps.get_app_config("layline_observability").ready()
