"""The project with error capture on but the metrics middleware left out."""

from tests.project.settings import *  # noqa: F403

MIDDLEWARE = ["tests.project.middleware.block_forbidden_path"]
