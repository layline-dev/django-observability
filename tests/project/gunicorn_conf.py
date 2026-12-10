"""Gunicorn configuration for the process tests.

The package's two hooks are wrapped only to log when each ran, so the tests
can assert the order of events across processes.
"""

import os

from layline_observability import gunicorn as hooks

bind = os.environ["BIND"]
workers = 2
worker_class = os.environ.get("WORKER_CLASS", "sync")
preload_app = os.environ.get("PRELOAD_APP") == "1"
graceful_timeout = 5
# Gunicorn 25.1 and newer open a control socket. Kept with the test's files,
# so servers running side by side do not share one.
control_socket = os.path.join(os.path.dirname(os.environ["HOOK_LOG"]), "gunicorn.ctl")


def _log(event: str) -> None:
    with open(os.environ["HOOK_LOG"], "a") as file:
        file.write(f"{event} {os.getpid()}\n")


def when_ready(server):
    hooks.when_ready(server)
    _log("when_ready")


def post_fork(server, worker):
    _log("post_fork")


def child_exit(server, worker):
    hooks.child_exit(server, worker)
    _log("child_exit")
