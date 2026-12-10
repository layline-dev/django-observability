"""Gunicorn server hooks for multi-worker metrics.

Import both into the Gunicorn configuration file::

    from layline_observability.gunicorn import child_exit, when_ready

The start script must export ``PROMETHEUS_MULTIPROC_DIR`` and empty that
directory before Gunicorn starts. This module never deletes anything.
"""

import os
from typing import Protocol

from django.conf import settings as django_settings
from django.core.exceptions import ImproperlyConfigured
from prometheus_client import multiprocess

from layline_observability import _runtime
from layline_observability._conf import Settings, get_settings

__all__ = ["child_exit", "when_ready"]

_DIRECTORY_VARIABLE = "PROMETHEUS_MULTIPROC_DIR"


class _Config(Protocol):
    preload_app: bool


class _Arbiter(Protocol):
    cfg: _Config


class _Worker(Protocol):
    pid: int


def when_ready(server: _Arbiter) -> None:
    """Start the one metrics listener, in the master, before any worker exists.

    Refuses to start, which stops Gunicorn with a non-zero exit before it
    forks a worker, unless ``PROMETHEUS_MULTIPROC_DIR`` names an existing,
    completely empty directory and ``preload_app`` is off. Does nothing when
    ``OBSERVABILITY["METRICS"]["LISTEN"]`` is None.
    """
    settings = _settings_in_master()
    listen = settings.metrics.listen
    if listen is None:
        return
    directory = os.environ.get(_DIRECTORY_VARIABLE)
    if not directory:
        raise ImproperlyConfigured(
            f"{_DIRECTORY_VARIABLE} is not set. The start script must export it "
            "before Gunicorn starts, so every worker writes its metrics there "
            "for the master to serve."
        )
    if server.cfg.preload_app:
        raise ImproperlyConfigured(
            "preload_app is on. With it the master imports the application "
            "before this hook runs and may already have written metric files, "
            "which cannot be told apart from files left by an earlier run. "
            "Turn preload_app off to use multi-worker metrics."
        )
    _require_empty_directory(directory)
    _runtime.start_multiprocess(settings, listen, directory)


def child_exit(server: _Arbiter, worker: _Worker) -> None:
    """Tell prometheus-client a worker is gone, so its live gauges are dropped."""
    if os.environ.get(_DIRECTORY_VARIABLE):
        multiprocess.mark_process_dead(worker.pid)


def _settings_in_master() -> Settings:
    if not django_settings.configured and not os.environ.get("DJANGO_SETTINGS_MODULE"):
        raise ImproperlyConfigured(
            "DJANGO_SETTINGS_MODULE is not set in the Gunicorn master. Workers "
            "usually get it from wsgi.py or asgi.py, which the master never "
            "imports. Export it in the start script, or set it with raw_env in "
            "the Gunicorn configuration file."
        )
    return get_settings()


def _require_empty_directory(directory: str) -> None:
    try:
        entries = sorted(os.listdir(directory))
    except (FileNotFoundError, NotADirectoryError) as error:
        raise ImproperlyConfigured(
            f"{_DIRECTORY_VARIABLE}={directory!r} is not a directory. The start "
            "script must create it before Gunicorn starts."
        ) from error
    if entries:
        shown = ", ".join(entries[:5]) + (", ..." if len(entries) > 5 else "")
        raise ImproperlyConfigured(
            f"{_DIRECTORY_VARIABLE}={directory!r} must be empty when Gunicorn "
            f"starts, but contains: {shown}. Metric files from an earlier run "
            "would be added to the new totals. The start script must empty the "
            "directory before every start; this package never deletes files."
        )
