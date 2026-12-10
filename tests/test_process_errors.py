"""Error capture in fresh processes: startup rules, and a real Celery worker."""

import json
import subprocess
import sys

import pytest
from celery import Celery

from tests import errors, fakes, servers

pytestmark = pytest.mark.process


def setup_django(tmp_path, settings_module, dsn):
    """Run `django.setup()` in a new process and return what the probe saw."""
    env = servers.environment(
        tmp_path, servers.free_port(), DJANGO_SETTINGS_MODULE=settings_module
    )
    probe = subprocess.run(
        [sys.executable, "tests/project/setup_probe.py"],
        cwd=servers.REPOSITORY,
        env={**env, "ERRORS_DSN": dsn},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert probe.returncode == 0, probe.stderr
    return json.loads(probe.stdout)


def test_setup_starts_the_one_client(tmp_path):
    seen = setup_django(tmp_path, "tests.project.settings", errors.DSN)

    assert seen["outcome"] == "started"
    assert len(seen["init_calls"]) == 1
    assert seen["initialized"] is True
    assert seen["release"] == "1.2.3"


def test_setup_without_the_middleware_fails_before_any_client_starts(tmp_path):
    seen = setup_django(
        tmp_path, "tests.project.settings_without_middleware", errors.DSN
    )

    assert seen["outcome"].startswith(
        "ImproperlyConfigured: layline_observability.E006"
    )
    assert seen["init_calls"] == []
    assert seen["initialized"] is False


def test_setup_beside_the_projects_own_client_fails_and_leaves_it_alone(tmp_path):
    seen = setup_django(tmp_path, "tests.project.settings_with_own_client", errors.DSN)

    assert seen["outcome"].startswith(
        "ImproperlyConfigured: An error client is already"
    )
    # The one call is the project's own, and its client is still the active one.
    assert seen["init_calls"] == [["dsn"]]
    assert seen["initialized"] is True
    assert seen["release"] != "1.2.3"


def test_celery_worker_captures_a_task_error_redacted(tmp_path):
    folder = tmp_path / "broker"
    folder.mkdir()
    with errors.collector() as (dsn, received):
        env = servers.environment(
            tmp_path,
            servers.free_port(),
            ERRORS_DSN=dsn,
            CELERY_FOLDER=str(folder),
            FIELD_ENCRYPTION_KEY=fakes.SHAPELESS,
        )
        worker = servers.spawn(
            [
                sys.executable,
                *("-m", "celery", "-A", "tests.project.celery_app", "worker"),
                *("--pool", "solo", "--loglevel", "INFO"),
                *("--without-gossip", "--without-mingle", "--without-heartbeat"),
            ],
            tmp_path,
            env,
            (0, 0),
        )
        try:
            client = Celery(
                broker_url="filesystem://",
                broker_transport_options={
                    "data_folder_in": str(folder),
                    "data_folder_out": str(folder),
                    "control_folder": str(folder / "control"),
                },
            )
            client.send_task(
                "shop.charge",
                args=[fakes.CARD],
                kwargs={"token": "task-token-value", "note": fakes.SHAPELESS},
            )
            servers.wait_until(
                lambda: any(b'"type":"event"' in body for body in received),
                seconds=60,
                what=f"the worker to report the task error:\n{worker.output}",
            )
        finally:
            assert worker.stop() == 0, worker.output

    sent = b"\n".join(received).decode()
    assert sent.count('"type":"event"') == 1
    assert "MARKER-TASK could not charge" in sent
    assert "shop.charge" in sent
    for secret in (fakes.CARD, "task-token-value", fakes.SHAPELESS):
        assert secret not in sent
