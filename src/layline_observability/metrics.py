"""The metrics entry points a project uses directly."""

import os

from django.core.exceptions import ImproperlyConfigured

from layline_observability import _runtime
from layline_observability._collectors import QueueSnapshot
from layline_observability._conf import get_settings

__all__ = ["QueueSnapshot", "start_metrics_server"]


def start_metrics_server() -> None:
    """Start the metrics listener of a single-process server.

    Call it once from the module only the web server imports, such as
    ``asgi.py``, after the application is created. It reads the address from
    ``OBSERVABILITY["METRICS"]["LISTEN"]`` and does nothing if that is None.
    Calling it again with unchanged settings does nothing.

    Raises ``ImproperlyConfigured`` if the setting is invalid or the process is
    in Prometheus multiprocess mode, and ``OSError`` if the address cannot be
    bound.
    """
    settings = get_settings()
    listen = settings.metrics.listen
    if listen is None:
        return
    if os.environ.keys() & {"PROMETHEUS_MULTIPROC_DIR", "prometheus_multiproc_dir"}:
        raise ImproperlyConfigured(
            "PROMETHEUS_MULTIPROC_DIR is set, so this process writes its metrics "
            "to files for another process to serve. start_metrics_server() is "
            "for single-process servers; under Gunicorn use the hooks in "
            "layline_observability.gunicorn instead."
        )
    _runtime.start_single_process(settings, listen)
