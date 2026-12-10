"""Settings for the test project.

The in-process tests use them as they are. The process tests run the project
under real servers and choose the behavior through environment variables, the
way a deployment would.
"""

import os

SECRET_KEY = "test-only"
USE_TZ = True
ROOT_URLCONF = "tests.project.urls"
ALLOWED_HOSTS = ["127.0.0.1", "localhost", "testserver"]

INSTALLED_APPS = ["layline_observability", "tests.project"]
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

MIDDLEWARE = [
    "layline_observability.middleware.MetricsMiddleware",
    "tests.project.middleware.block_forbidden_path",
]

# Records every connection attempt, so a test can prove none was made.
DATABASES = {
    "default": {"ENGINE": "tests.project.tripwire_db", "NAME": ":memory:"},
}

OBSERVABILITY = {
    "SERVICE": "shop-api",
    "COMPONENT": os.environ.get("COMPONENT"),
    "ENVIRONMENT": os.environ.get("ENVIRONMENT", "test"),
    "RELEASE": os.environ.get("RELEASE", "1.2.3"),
    "METRICS": {
        "LISTEN": os.environ.get("METRICS_ADDR"),
        "QUEUES": {
            "orders": os.environ.get("QUEUE_READER", "tests.readers.read_orders"),
        },
    },
    "ERRORS": {"DSN": os.environ.get("ERRORS_DSN")},
}

# A secret with no recognizable shape, to be redacted by its setting name.
FIELD_ENCRYPTION_KEY = os.environ.get("FIELD_ENCRYPTION_KEY", "")

# The Celery process test uses the filesystem broker: no server, no network.
CELERY_FOLDER = os.environ.get("CELERY_FOLDER", "")
CELERY_BROKER_URL = "filesystem://"
CELERY_BROKER_TRANSPORT_OPTIONS = {
    "data_folder_in": CELERY_FOLDER,
    "data_folder_out": CELERY_FOLDER,
    "control_folder": os.path.join(CELERY_FOLDER, "control"),
}
CELERY_TASK_IGNORE_RESULT = True
