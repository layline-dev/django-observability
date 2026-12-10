"""Views, URLs and entry points of the benchmark project."""

import logging
import os

from django.core.asgi import get_asgi_application
from django.core.wsgi import get_wsgi_application
from django.db import connection
from django.http import HttpRequest, HttpResponse
from django.urls import path

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "settings")
logger = logging.getLogger("benchmark")


def trivial(request: HttpRequest) -> HttpResponse:
    return HttpResponse("ok")


async def trivial_async(request: HttpRequest) -> HttpResponse:
    return HttpResponse("ok")


def work(request: HttpRequest) -> HttpResponse:
    """Five queries and five log lines: what error capture keeps breadcrumbs of."""
    for number in range(5):
        with connection.cursor() as cursor:
            cursor.execute("SELECT %s", [number])
        logger.info("step %s done", number)
    return HttpResponse("ok")


urlpatterns = [
    path("", trivial, name="trivial"),
    path("async/", trivial_async, name="trivial-async"),
    path("work/", work, name="work"),
]

application = get_wsgi_application()
asgi_application = get_asgi_application()
