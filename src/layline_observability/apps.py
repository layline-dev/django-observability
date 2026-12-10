from django.apps import AppConfig
from django.core.checks import register

from layline_observability._checks import ALL_CHECKS
from layline_observability._conf import get_settings


class ObservabilityConfig(AppConfig):
    name = "layline_observability"
    verbose_name = "Observability"

    def ready(self) -> None:
        for check in ALL_CHECKS:
            register(check)
        # Enforced here, not only by the checks above: Gunicorn, Daphne and
        # Celery load the apps but never run `manage.py check`.
        settings = get_settings()
        if settings.errors.dsn is not None:
            # Imported here because it needs sentry-sdk, an optional extra.
            from layline_observability import _errors  # noqa: PLC0415

            _errors.start_error_capture(settings)
