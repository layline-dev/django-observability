"""SQLite, plus a line in a marker file each time a connection is opened."""

import os
from typing import Any

from django.db.backends.sqlite3 import base


class DatabaseWrapper(base.DatabaseWrapper):
    def get_new_connection(self, conn_params: dict[str, Any]) -> Any:
        marker = os.environ.get("TRIPWIRE_MARKER")
        if marker:
            with open(marker, "a") as file:
                file.write(f"connection opened by pid {os.getpid()}\n")
        return super().get_new_connection(conn_params)
