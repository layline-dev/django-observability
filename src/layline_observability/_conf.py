"""Reads and validates the ``OBSERVABILITY`` setting.

One validation serves two callers. ``get_settings`` enforces it in every
process, including servers that never run ``manage.py check``; the system
checks report the same problems one by one under their stable IDs.
"""

import importlib.util
import ipaddress
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from django.conf import settings as django_settings
from django.core.exceptions import ImproperlyConfigured
from django.utils.module_loading import import_string

APP_LABEL = "layline_observability"
MIDDLEWARE_PATH = "layline_observability.middleware.MetricsMiddleware"

TOP_LEVEL_KEYS = {
    "SERVICE",
    "COMPONENT",
    "ENVIRONMENT",
    "RELEASE",
    "METRICS",
    "ERRORS",
}
METRICS_KEYS = {"LISTEN", "ALLOW_NON_LOOPBACK", "QUEUES", "QUEUE_READ_TIMEOUT"}
ERRORS_KEYS = {"DSN", "REDACT_KEYS", "REDACT_PATTERNS", "SDK_OPTIONS"}

DEFAULT_QUEUE_READ_TIMEOUT = 5.0

# Options the package sets itself. Overriding any of them through SDK_OPTIONS
# would split the service identity or bypass redaction.
RESERVED_SDK_OPTIONS = frozenset(
    {"dsn", "release", "environment", "before_send", "transport"}
)

IDENTITY_VALUE = re.compile(r"[!-~]{1,128}")
QUEUE_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
LISTEN_ADDRESS = re.compile(r"(?:\[(?P<v6>[^\]]+)\]|(?P<host>[^:\[\]]+)):(?P<port>\d+)")

type QueueReaderReference = str | Callable[[], Any]


@dataclass(frozen=True)
class Problem:
    """One thing wrong with the setting, under the system check that reports it."""

    check_id: str
    message: str

    def __str__(self) -> str:
        return f"{APP_LABEL}.{self.check_id}: {self.message}"


@dataclass(frozen=True)
class ListenAddress:
    host: str
    port: int

    @property
    def is_loopback(self) -> bool:
        """True only for a literal loopback IP; resolving a name would need DNS."""
        try:
            return ipaddress.ip_address(self.host).is_loopback
        except ValueError:
            return False


@dataclass(frozen=True)
class MetricsSettings:
    listen: ListenAddress | None = None
    allow_non_loopback: bool = False
    queues: Mapping[str, QueueReaderReference] = field(default_factory=dict)
    queue_read_timeout: float = DEFAULT_QUEUE_READ_TIMEOUT


@dataclass(frozen=True)
class ErrorSettings:
    dsn: str | None = field(default=None, repr=False)
    redact_keys: tuple[str, ...] = ()
    redact_patterns: tuple[str, ...] = ()
    sdk_options: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Settings:
    service: str
    environment: str
    release: str
    metrics: MetricsSettings
    errors: ErrorSettings
    # Which process of the service this is, such as "web" or "worker".
    component: str | None = None


def get_settings() -> Settings:
    """Return the validated setting, or raise naming every problem found."""
    settings, problems = read_settings()
    if settings is None:
        raise ImproperlyConfigured(" ".join(str(problem) for problem in problems))
    return settings


def read_settings() -> tuple[Settings | None, list[Problem]]:
    """Return the parsed setting and its problems. No setting if any problem."""
    raw = getattr(django_settings, "OBSERVABILITY", None)
    if not isinstance(raw, dict):
        return None, [Problem("E001", "The OBSERVABILITY setting must be a dict.")]

    problems = _unknown_keys("OBSERVABILITY", raw, TOP_LEVEL_KEYS)
    for key in ("SERVICE", "ENVIRONMENT", "RELEASE"):
        problems.extend(_check_identity(key, raw.get(key)))
    if raw.get("COMPONENT") is not None:
        problems.extend(_check_identity("COMPONENT", raw["COMPONENT"]))
    metrics = _read_metrics(raw.get("METRICS", {}), problems)
    errors = _read_errors(raw.get("ERRORS", {}), problems)
    if problems:
        return None, problems
    return (
        Settings(
            service=raw["SERVICE"],
            environment=raw["ENVIRONMENT"],
            release=raw["RELEASE"],
            metrics=metrics,
            errors=errors,
            component=raw.get("COMPONENT"),
        ),
        [],
    )


def resolve_queue_readers(metrics: MetricsSettings) -> dict[str, Callable[[], Any]]:
    """Return each queue's reader, importing those given as a dotted path."""
    readers, problems = load_queue_readers(metrics)
    if problems:
        raise ImproperlyConfigured(" ".join(str(problem) for problem in problems))
    return readers


def load_queue_readers(
    metrics: MetricsSettings,
) -> tuple[dict[str, Callable[[], Any]], list[Problem]]:
    """Return the usable queue readers and a problem for each unusable one."""
    readers = {}
    problems = []
    for name, reference in metrics.queues.items():
        reader = reference
        reason = "it is not callable"
        if isinstance(reference, str):
            try:
                reader = import_string(reference)
            except ImportError as error:
                reason = f"the import failed ({error})"
        if callable(reader):
            readers[name] = reader
        else:
            problems.append(
                Problem(
                    "E005",
                    f"OBSERVABILITY['METRICS']['QUEUES'][{name!r}] is "
                    f"{reference!r}, which cannot be used as a queue reader: "
                    f"{reason}.",
                )
            )
    return readers, problems


def _unknown_keys(where: str, raw: dict[Any, Any], known: set[str]) -> list[Problem]:
    unknown = sorted(str(key) for key in set(raw) - known)
    if not unknown:
        return []
    return [Problem("E001", f"{where} has unknown keys: {', '.join(unknown)}.")]


def _check_identity(key: str, value: object) -> list[Problem]:
    if not isinstance(value, str) or not IDENTITY_VALUE.fullmatch(value):
        return [
            Problem(
                "E001",
                f"OBSERVABILITY[{key!r}] must be 1 to 128 printable ASCII "
                "characters with no spaces.",
            )
        ]
    if key == "RELEASE" and value.lower() == "unknown":
        return [
            Problem(
                "E001",
                "OBSERVABILITY['RELEASE'] must identify the deployed build, such "
                "as an image tag or commit SHA; 'unknown' is not accepted.",
            )
        ]
    return []


def _read_metrics(raw: object, problems: list[Problem]) -> MetricsSettings:
    where = "OBSERVABILITY['METRICS']"
    if not isinstance(raw, dict):
        problems.append(Problem("E001", f"{where} must be a dict."))
        return MetricsSettings()
    problems.extend(_unknown_keys(where, raw, METRICS_KEYS))

    allow_non_loopback = raw.get("ALLOW_NON_LOOPBACK", False)
    if not isinstance(allow_non_loopback, bool):
        problems.append(
            Problem("E001", f"{where}['ALLOW_NON_LOOPBACK'] must be True or False.")
        )

    listen = _parse_listen(raw.get("LISTEN"), problems)
    if listen is not None and not listen.is_loopback and allow_non_loopback is not True:
        problems.append(
            Problem(
                "E003",
                f"{where}['LISTEN'] host {listen.host!r} is not a loopback IP "
                "address, so the metrics would be served to other machines. Set "
                "ALLOW_NON_LOOPBACK to True if that is intended.",
            )
        )

    queues = raw.get("QUEUES", {})
    if isinstance(queues, dict):
        for name, reference in queues.items():
            problems.extend(_check_queue(name, reference))
    else:
        problems.append(Problem("E001", f"{where}['QUEUES'] must be a dict."))

    timeout = raw.get("QUEUE_READ_TIMEOUT", DEFAULT_QUEUE_READ_TIMEOUT)
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        problems.append(
            Problem(
                "E001",
                f"{where}['QUEUE_READ_TIMEOUT'] must be a positive number of seconds.",
            )
        )
        timeout = DEFAULT_QUEUE_READ_TIMEOUT

    return MetricsSettings(
        listen=listen,
        allow_non_loopback=allow_non_loopback is True,
        queues=dict(queues) if isinstance(queues, dict) else {},
        queue_read_timeout=float(timeout),
    )


def _parse_listen(value: object, problems: list[Problem]) -> ListenAddress | None:
    if value is None:
        return None
    match = LISTEN_ADDRESS.fullmatch(value) if isinstance(value, str) else None
    if match is None or not 1 <= int(match["port"]) <= 65535:
        problems.append(
            Problem(
                "E001",
                "OBSERVABILITY['METRICS']['LISTEN'] must be None or 'host:port' "
                "with a port from 1 to 65535, such as '127.0.0.1:9101' or "
                "'[::1]:9101'.",
            )
        )
        return None
    return ListenAddress(match["v6"] or match["host"], int(match["port"]))


def _check_queue(name: object, reference: object) -> list[Problem]:
    where = f"OBSERVABILITY['METRICS']['QUEUES'][{name!r}]"
    if not isinstance(name, str) or not QUEUE_NAME.fullmatch(name):
        return [
            Problem(
                "E005",
                f"{where}: a queue name becomes a metric label, so it must be a "
                "fixed token of 1 to 64 ASCII letters, digits, '_' or '-'.",
            )
        ]
    is_path = isinstance(reference, str) and "." in reference
    if not is_path and not callable(reference):
        return [
            Problem(
                "E005",
                f"{where} must be a callable or the dotted path of one, "
                f"not {reference!r}.",
            )
        ]
    return []


def _read_errors(raw: object, problems: list[Problem]) -> ErrorSettings:
    where = "OBSERVABILITY['ERRORS']"
    if not isinstance(raw, dict):
        problems.append(Problem("E001", f"{where} must be a dict."))
        return ErrorSettings()
    problems.extend(_unknown_keys(where, raw, ERRORS_KEYS))

    dsn = raw.get("DSN")
    if dsn is not None and (not isinstance(dsn, str) or not dsn):
        problems.append(
            Problem(
                "E001",
                f"{where}['DSN'] must be a non-empty string, or None to disable "
                "error capture.",
            )
        )
        dsn = None

    redact_keys = _string_list(f"{where}['REDACT_KEYS']", raw, "REDACT_KEYS", problems)
    redact_patterns = _string_list(
        f"{where}['REDACT_PATTERNS']", raw, "REDACT_PATTERNS", problems
    )
    for pattern in redact_patterns:
        try:
            re.compile(pattern)
        except re.error as error:
            problems.append(
                Problem(
                    "E001",
                    f"{where}['REDACT_PATTERNS'] entry {pattern!r} is not a valid "
                    f"regular expression: {error}.",
                )
            )

    sdk_options = raw.get("SDK_OPTIONS", {})
    if not isinstance(sdk_options, dict) or not all(
        isinstance(option, str) for option in sdk_options
    ):
        problems.append(
            Problem("E001", f"{where}['SDK_OPTIONS'] must be a dict with string keys.")
        )
        sdk_options = {}
    reserved = sorted(RESERVED_SDK_OPTIONS.intersection(sdk_options))
    if reserved:
        problems.append(
            Problem(
                "E004",
                f"{where}['SDK_OPTIONS'] sets {', '.join(reserved)}, which the "
                "package sets itself and does not allow to be overridden.",
            )
        )

    if dsn is not None:
        problems.extend(_check_capture_prerequisites())

    return ErrorSettings(
        dsn=dsn,
        redact_keys=redact_keys,
        redact_patterns=redact_patterns,
        sdk_options=dict(sdk_options),
    )


def _string_list(
    where: str, raw: dict[Any, Any], key: str, problems: list[Problem]
) -> tuple[str, ...]:
    value = raw.get(key, ())
    if not isinstance(value, (list, tuple)) or not all(
        isinstance(item, str) and item for item in value
    ):
        problems.append(
            Problem("E001", f"{where} must be a list of non-empty strings.")
        )
        return ()
    return tuple(value)


def _check_capture_prerequisites() -> list[Problem]:
    problems = []
    if importlib.util.find_spec("sentry_sdk") is None:
        problems.append(
            Problem(
                "E004",
                "OBSERVABILITY['ERRORS']['DSN'] is set, but sentry-sdk is not "
                "installed. Install the extra: "
                '`pip install "layline-django-observability[errors]"`.',
            )
        )
    if MIDDLEWARE_PATH not in django_settings.MIDDLEWARE:
        problems.append(
            Problem(
                "E006",
                "OBSERVABILITY['ERRORS']['DSN'] is set, but MIDDLEWARE does not "
                f"list {MIDDLEWARE_PATH!r}. The middleware is what notices "
                "another error client replacing this one.",
            )
        )
    return problems
