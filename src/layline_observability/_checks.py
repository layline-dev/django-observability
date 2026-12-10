"""Django system checks. They never touch the database or the network.

The settings problems reported here are also enforced when the app loads, so
a server that never runs ``manage.py check`` still refuses bad configuration.
"""

from django.conf import settings as django_settings
from django.core.checks import CheckMessage, Error, Warning

from layline_observability._conf import (
    APP_LABEL,
    MIDDLEWARE_PATH,
    Problem,
    load_queue_readers,
    read_settings,
)

SETTINGS_HINT = "See the Settings section of the layline-django-observability README."


def check_settings(**kwargs: object) -> list[CheckMessage]:
    """E001, E003, E004, E005 and E006: everything wrong with OBSERVABILITY."""
    _, problems = read_settings()
    return [_error(problem) for problem in problems]


def check_queue_readers(**kwargs: object) -> list[CheckMessage]:
    """E005: a queue reader given as a dotted path that cannot be imported."""
    settings, _ = read_settings()
    if settings is None:
        return []
    _, problems = load_queue_readers(settings.metrics)
    return [_error(problem) for problem in problems]


def check_middleware(**kwargs: object) -> list[CheckMessage]:
    """E002, W001 and W002: where the middleware sits, and what sits beside it."""
    middleware = list(django_settings.MIDDLEWARE)
    messages: list[CheckMessage] = []
    if middleware.count(MIDDLEWARE_PATH) > 1:
        messages.append(
            Error(
                f"MIDDLEWARE lists {MIDDLEWARE_PATH!r} more than once, so every "
                "request would be counted more than once.",
                hint="List it once, first.",
                id=f"{APP_LABEL}.E002",
            )
        )
    if MIDDLEWARE_PATH in middleware and middleware[0] != MIDDLEWARE_PATH:
        messages.append(
            Warning(
                f"{MIDDLEWARE_PATH!r} is not first in MIDDLEWARE.",
                hint="A response produced by a middleware listed before it is "
                "not counted, and time spent there is not measured. List it "
                "first.",
                id=f"{APP_LABEL}.W001",
            )
        )
    if any(path.startswith("django_prometheus.") for path in middleware):
        messages.append(
            Warning(
                "MIDDLEWARE also lists django-prometheus middleware, so every "
                "request is measured twice under two sets of metric names.",
                hint="Remove one of the two.",
                id=f"{APP_LABEL}.W002",
            )
        )
    return messages


def _error(problem: Problem) -> Error:
    return Error(
        problem.message, hint=SETTINGS_HINT, id=f"{APP_LABEL}.{problem.check_id}"
    )


ALL_CHECKS = (check_settings, check_queue_readers, check_middleware)
