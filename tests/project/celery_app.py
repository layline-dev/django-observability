"""Celery application for the test project, set up as Celery's Django guide does."""

import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "tests.project.settings")

app = Celery("shop")
app.config_from_object("django.conf:settings", namespace="CELERY")


@app.task(name="shop.charge")
def charge(card: str, *, token: str, note: str) -> None:
    raise RuntimeError(f"MARKER-TASK could not charge {card}")
