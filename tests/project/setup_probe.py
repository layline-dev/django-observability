"""Run `django.setup()` alone and report what happened to the error client.

No `manage.py`, no system checks, no request: what a server or worker does.
"""

import json

import django
import sentry_sdk

init_calls = []
real_init = sentry_sdk.init


def recording_init(*args, **options):
    init_calls.append(sorted(options))
    return real_init(*args, **options)


sentry_sdk.init = recording_init

try:
    django.setup()
    outcome = "started"
except Exception as error:
    outcome = f"{type(error).__name__}: {error}"

print(  # noqa: T201
    json.dumps(
        {
            "outcome": outcome,
            "init_calls": init_calls,
            "initialized": sentry_sdk.is_initialized(),
            "release": sentry_sdk.get_client().options.get("release"),
        }
    )
)
