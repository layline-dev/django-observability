"""Queue readers that settings in the tests refer to by dotted path."""

from django.db import connection

from layline_observability.metrics import QueueSnapshot

NOT_CALLABLE = "a string, not a reader"


def read_orders() -> QueueSnapshot:
    return QueueSnapshot(depth=3, oldest_age_seconds=12.5)


def read_orders_from_database() -> QueueSnapshot:
    """Query the database on the scrape thread, then give the connection back."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 3")
            depth = cursor.fetchone()[0]
    finally:
        connection.close()
    return QueueSnapshot(depth=depth, oldest_age_seconds=12.5)
