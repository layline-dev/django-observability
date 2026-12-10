import importlib.util

import pytest
from django.core.exceptions import ImproperlyConfigured

from layline_observability._conf import (
    ListenAddress,
    get_settings,
    read_settings,
    resolve_queue_readers,
)
from tests.readers import read_orders

MIDDLEWARE = "layline_observability.middleware.MetricsMiddleware"
BASE = {"SERVICE": "shop-api", "ENVIRONMENT": "staging", "RELEASE": "1.2.3"}


def problems(settings, block):
    settings.OBSERVABILITY = block
    return [(p.check_id, p.message) for p in read_settings()[1]]


def problem_ids(settings, block):
    return [check_id for check_id, _ in problems(settings, block)]


def test_minimal_block_gets_defaults(settings):
    settings.OBSERVABILITY = BASE

    parsed = get_settings()

    assert (parsed.service, parsed.environment, parsed.release) == (
        "shop-api",
        "staging",
        "1.2.3",
    )
    assert parsed.component is None
    assert parsed.metrics.listen is None
    assert parsed.metrics.allow_non_loopback is False
    assert parsed.metrics.queues == {}
    assert parsed.metrics.queue_read_timeout == 5.0
    assert parsed.errors.dsn is None
    assert parsed.errors.redact_keys == ()
    assert parsed.errors.redact_patterns == ()
    assert parsed.errors.sdk_options == {}


def test_full_block_is_parsed(settings):
    settings.OBSERVABILITY = {
        **BASE,
        "METRICS": {
            "LISTEN": "127.0.0.1:9101",
            "QUEUES": {"orders": "tests.readers.read_orders"},
            "QUEUE_READ_TIMEOUT": 2,
        },
        "ERRORS": {
            "DSN": "https://public@errors.example.com/1",
            "REDACT_KEYS": ["tenant_key"],
            "REDACT_PATTERNS": [r"shop_[a-z0-9]{8}"],
            "SDK_OPTIONS": {"max_breadcrumbs": 50},
        },
    }

    parsed = get_settings()

    assert parsed.metrics.listen == ListenAddress("127.0.0.1", 9101)
    assert parsed.metrics.queues == {"orders": "tests.readers.read_orders"}
    assert parsed.metrics.queue_read_timeout == 2.0
    assert parsed.errors.redact_keys == ("tenant_key",)
    assert parsed.errors.redact_patterns == (r"shop_[a-z0-9]{8}",)
    assert parsed.errors.sdk_options == {"max_breadcrumbs": 50}


def test_component_is_optional_and_kept(settings):
    settings.OBSERVABILITY = {**BASE, "COMPONENT": "worker"}

    assert get_settings().component == "worker"

    settings.OBSERVABILITY = {**BASE, "COMPONENT": None}
    assert get_settings().component is None


def test_dsn_is_kept_out_of_the_repr(settings):
    dsn = "https://public@errors.example.com/1"
    settings.OBSERVABILITY = {**BASE, "ERRORS": {"DSN": dsn}}

    assert dsn not in repr(get_settings())


def test_missing_setting_is_e001(settings):
    del settings.OBSERVABILITY

    _, found = read_settings()

    assert [p.check_id for p in found] == ["E001"]
    with pytest.raises(ImproperlyConfigured, match="layline_observability.E001"):
        get_settings()


@pytest.mark.parametrize(
    "block",
    [
        "not a dict",
        {**BASE, "SURPRISE": 1},
        {"ENVIRONMENT": "staging", "RELEASE": "1.2.3"},
        {**BASE, "SERVICE": ""},
        {**BASE, "SERVICE": "shop api"},
        {**BASE, "SERVICE": 7},
        {**BASE, "ENVIRONMENT": "sta\nging"},
        {**BASE, "COMPONENT": ""},
        {**BASE, "COMPONENT": "web worker"},
        {**BASE, "COMPONENT": 3},
        {**BASE, "RELEASE": ""},
        {**BASE, "RELEASE": "unknown"},
        {**BASE, "RELEASE": "Unknown"},
        {**BASE, "RELEASE": None},
        {**BASE, "METRICS": []},
        {**BASE, "METRICS": {"PORT": 9101}},
        {**BASE, "METRICS": {"LISTEN": "9101"}},
        {**BASE, "METRICS": {"LISTEN": "127.0.0.1:0"}},
        {**BASE, "METRICS": {"LISTEN": "127.0.0.1:70000"}},
        {**BASE, "METRICS": {"LISTEN": "127.0.0.1:http"}},
        {**BASE, "METRICS": {"LISTEN": ":9101"}},
        {**BASE, "METRICS": {"LISTEN": "::1:9101"}},
        {**BASE, "METRICS": {"LISTEN": 9101}},
        {**BASE, "METRICS": {"ALLOW_NON_LOOPBACK": "yes"}},
        {**BASE, "METRICS": {"QUEUES": ["orders"]}},
        {**BASE, "METRICS": {"QUEUE_READ_TIMEOUT": 0}},
        {**BASE, "METRICS": {"QUEUE_READ_TIMEOUT": -1}},
        {**BASE, "METRICS": {"QUEUE_READ_TIMEOUT": float("inf")}},
        {**BASE, "METRICS": {"QUEUE_READ_TIMEOUT": True}},
        {**BASE, "METRICS": {"QUEUE_READ_TIMEOUT": "5"}},
        {**BASE, "ERRORS": "dsn"},
        {**BASE, "ERRORS": {"URL": "x"}},
        {**BASE, "ERRORS": {"DSN": ""}},
        {**BASE, "ERRORS": {"DSN": 5}},
        {**BASE, "ERRORS": {"REDACT_KEYS": "password"}},
        {**BASE, "ERRORS": {"REDACT_KEYS": [""]}},
        {**BASE, "ERRORS": {"REDACT_PATTERNS": ["("]}},
        {**BASE, "ERRORS": {"REDACT_PATTERNS": [5]}},
        {**BASE, "ERRORS": {"SDK_OPTIONS": []}},
        {**BASE, "ERRORS": {"SDK_OPTIONS": {5: 1}}},
    ],
)
def test_malformed_block_is_e001(settings, block):
    assert problem_ids(settings, block) == ["E001"]


def test_every_problem_is_reported_at_once(settings):
    block = {"SERVICE": "", "ENVIRONMENT": "", "RELEASE": "", "EXTRA": 1}
    settings.OBSERVABILITY = block

    assert len(read_settings()[1]) == 4
    with pytest.raises(ImproperlyConfigured) as raised:
        get_settings()
    for key in block:
        assert key in str(raised.value)


@pytest.mark.parametrize(
    ("listen", "host", "port", "loopback"),
    [
        ("127.0.0.1:9101", "127.0.0.1", 9101, True),
        ("127.8.9.10:9101", "127.8.9.10", 9101, True),
        ("[::1]:9101", "::1", 9101, True),
        ("0.0.0.0:9101", "0.0.0.0", 9101, False),  # noqa: S104
        ("10.0.0.5:9101", "10.0.0.5", 9101, False),
        ("[fd00::5]:9101", "fd00::5", 9101, False),
        # A name is never trusted to be loopback: checking would need DNS.
        ("localhost:9101", "localhost", 9101, False),
        ("metrics.internal:9101", "metrics.internal", 9101, False),
    ],
)
def test_listen_addresses(settings, listen, host, port, loopback):
    settings.OBSERVABILITY = {**BASE, "METRICS": {"LISTEN": listen}}

    address = ListenAddress(host, port)
    assert address.is_loopback is loopback
    if loopback:
        assert get_settings().metrics.listen == address
    else:
        assert problem_ids(settings, settings.OBSERVABILITY) == ["E003"]
        with pytest.raises(ImproperlyConfigured, match="ALLOW_NON_LOOPBACK"):
            get_settings()

    settings.OBSERVABILITY = {
        **BASE,
        "METRICS": {"LISTEN": listen, "ALLOW_NON_LOOPBACK": True},
    }
    assert get_settings().metrics.listen == address


def test_error_capture_without_the_sdk_is_e004(settings, monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    settings.MIDDLEWARE = [MIDDLEWARE]

    found = problems(settings, {**BASE, "ERRORS": {"DSN": "https://k@e.example/1"}})

    assert [check_id for check_id, _ in found] == ["E004"]
    assert "layline-django-observability[errors]" in found[0][1]


@pytest.mark.parametrize(
    "option", ["dsn", "release", "environment", "before_send", "transport"]
)
def test_reserved_sdk_option_is_e004(settings, option):
    block = {**BASE, "ERRORS": {"SDK_OPTIONS": {option: "x"}}}

    assert problem_ids(settings, block) == ["E004"]


@pytest.mark.parametrize("name", ["", "has space", "ümlaut", "a" * 65, 5, "a/b"])
def test_queue_name_that_is_not_a_token_is_e005(settings, name):
    block = {**BASE, "METRICS": {"QUEUES": {name: "tests.readers.read_orders"}}}

    assert problem_ids(settings, block) == ["E005"]


@pytest.mark.parametrize("reader", [None, 5, "nodots", ""])
def test_queue_reader_that_is_not_a_path_or_callable_is_e005(settings, reader):
    block = {**BASE, "METRICS": {"QUEUES": {"orders": reader}}}

    assert problem_ids(settings, block) == ["E005"]


def test_error_capture_without_the_middleware_is_e006(settings):
    settings.MIDDLEWARE = []
    block = {**BASE, "ERRORS": {"DSN": "https://k@e.example/1"}}

    assert problem_ids(settings, block) == ["E006"]

    settings.MIDDLEWARE = [MIDDLEWARE]
    assert problem_ids(settings, block) == []


def test_no_dsn_does_not_need_the_middleware(settings):
    settings.MIDDLEWARE = []

    assert problem_ids(settings, {**BASE, "ERRORS": {"DSN": None}}) == []


def test_resolve_queue_readers_imports_paths_and_keeps_callables(settings):
    settings.OBSERVABILITY = {
        **BASE,
        "METRICS": {
            "QUEUES": {"orders": "tests.readers.read_orders", "direct": read_orders}
        },
    }

    readers = resolve_queue_readers(get_settings().metrics)

    assert readers == {"orders": read_orders, "direct": read_orders}


@pytest.mark.parametrize(
    "path",
    ["tests.readers.missing", "no_such_module.read", "tests.readers.NOT_CALLABLE"],
)
def test_resolve_queue_readers_names_the_broken_path(settings, path):
    settings.OBSERVABILITY = {**BASE, "METRICS": {"QUEUES": {"orders": path}}}

    with pytest.raises(ImproperlyConfigured, match="layline_observability.E005") as e:
        resolve_queue_readers(get_settings().metrics)
    assert path in str(e.value)
