"""Gunicorn configuration for the benchmark arms that serve metrics."""

from layline_observability.gunicorn import child_exit, when_ready  # noqa: F401

# The master reads the settings in `when_ready` and never imports the project.
raw_env = ["DJANGO_SETTINGS_MODULE=settings"]
