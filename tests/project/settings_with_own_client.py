"""The project as it would be if it kept its own `sentry_sdk.init()` call."""

import os

import sentry_sdk

from tests.project.settings import *  # noqa: F403

sentry_sdk.init(dsn=os.environ["ERRORS_DSN"])
