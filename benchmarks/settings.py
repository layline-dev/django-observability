"""Django settings for the overhead benchmark.

The ARM environment variable chooses what is installed:

    baseline   Django alone
    metrics    the app and the metrics middleware
    errors     metrics, plus error capture started and idle
"""

import os

ARM = os.environ.get("ARM", "baseline")

SECRET_KEY = "benchmark-only"  # noqa: S105
ROOT_URLCONF = "project"
ALLOWED_HOSTS = ["*"]
INSTALLED_APPS = [] if ARM == "baseline" else ["layline_observability"]
MIDDLEWARE = (
    [] if ARM == "baseline" else ["layline_observability.middleware.MetricsMiddleware"]
)
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"null": {"class": "logging.NullHandler"}},
    "loggers": {"benchmark": {"handlers": ["null"], "level": "INFO"}},
}
OBSERVABILITY = {
    "SERVICE": "benchmark",
    "ENVIRONMENT": "local",
    "RELEASE": "0",
    "METRICS": {"LISTEN": os.environ.get("METRICS_ADDR")},
    # Nothing listens on port 9, and an idle client sends nothing anyway.
    "ERRORS": {"DSN": "http://public@127.0.0.1:9/1" if ARM == "errors" else None},
}
