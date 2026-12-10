"""Exercise an installed copy of the package, not the source tree.

Run it from outside the repository, with the interpreter of an environment
the built wheel was installed into:

    python /path/to/scripts/smoke_test.py

A test run from the repository root can pass against the source files while
the wheel is broken or missing a module. This one fails unless the package is
imported from site-packages.
"""

import importlib.util
import socket
import sys
import urllib.request
from importlib import metadata
from pathlib import Path

import django
from django.apps import apps
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.wsgi import get_wsgi_application
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory
from django.urls import path

import layline_observability
from layline_observability.metrics import QueueSnapshot, start_metrics_server


def ok(request: HttpRequest) -> HttpResponse:
    return HttpResponse("ok")


def read_orders() -> QueueSnapshot:
    return QueueSnapshot(depth=3, oldest_age_seconds=12.5)


urlpatterns = [path("ok/", ok, name="ok")]


def main() -> None:
    module = Path(layline_observability.__file__).resolve()
    repository = Path(__file__).resolve().parent.parent
    assert "site-packages" in module.parts, f"not an installed copy: {module}"
    assert repository not in module.parents, f"imported from the checkout: {module}"
    assert repository not in Path.cwd().parents, "run this from outside the checkout"
    assert Path.cwd() != repository, "run this from outside the checkout"
    version = metadata.version("layline-django-observability")
    assert version == layline_observability.__version__, version
    assert (module.parent / "py.typed").exists(), "py.typed is missing from the wheel"

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    settings.configure(
        SECRET_KEY="smoke-test-only",  # noqa: S106
        ROOT_URLCONF=__name__,
        ALLOWED_HOSTS=["testserver"],
        INSTALLED_APPS=["layline_observability"],
        MIDDLEWARE=["layline_observability.middleware.MetricsMiddleware"],
        OBSERVABILITY={
            "SERVICE": "shop-api",
            "ENVIRONMENT": "smoke",
            "RELEASE": "1.2.3",
            "METRICS": {
                "LISTEN": f"127.0.0.1:{port}",
                "QUEUES": {"orders": read_orders},
            },
        },
    )
    django.setup()

    application = get_wsgi_application()
    body = application(
        RequestFactory().get("/ok/").environ, lambda status, headers: None
    )
    assert b"".join(body) == b"ok"

    start_metrics_server()
    with urllib.request.urlopen(
        f"http://127.0.0.1:{port}/metrics", timeout=10
    ) as reply:  # noqa: S310
        scraped = reply.read().decode()
    for line in (
        'http_server_requests_total{method="GET",status="200",view="ok"} 1.0',
        'app_build_info{version="1.2.3"} 1.0',
        'app_queue_depth{queue="orders"} 3.0',
        'app_queue_collector_errors{queue="orders"} 0.0',
    ):
        assert line in scraped, f"missing from the scrape: {line}"

    check_error_capture_needs_the_extra()
    print(
        f"layline-django-observability {version} works as installed at {module.parent}"
    )


def check_error_capture_needs_the_extra() -> None:
    """With a DSN set, the app starts only if sentry-sdk is installed."""
    settings.OBSERVABILITY = {
        **settings.OBSERVABILITY,
        "ERRORS": {"DSN": "http://public@127.0.0.1:9/1"},
    }
    has_sdk = importlib.util.find_spec("sentry_sdk") is not None
    try:
        apps.get_app_config("layline_observability").ready()
    except ImproperlyConfigured as error:
        assert not has_sdk, error
        assert "layline_observability.E004" in str(error), error
    else:
        assert has_sdk, "A DSN was accepted without sentry-sdk installed."


if __name__ == "__main__":
    sys.exit(main())
