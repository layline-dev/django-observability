import copy

import pytest

from layline_observability._redaction import MASK, Redactor, collect_setting_secrets
from tests import fakes

SETTING_SECRET = fakes.SHAPELESS


@pytest.fixture
def redactor():
    return Redactor(
        extra_keys=["tenant_ref"],
        extra_patterns=[r"shop_[a-z0-9]{8}"],
        secret_values=[SETTING_SECRET],
    )


@pytest.mark.parametrize(
    "key",
    [
        "password",
        "PASSWORD",
        "db_password",
        "passwd",
        "secret",
        "client_secret",
        "token",
        "csrfmiddlewaretoken",
        "access_token",
        "refresh_token",
        "id_token",
        "api_key",
        "X-Api-Key",
        "apikey",
        "Authorization",
        "HTTP_AUTHORIZATION",
        "Cookie",
        "cookies",
        "sessionid",
        "session",
        "csrftoken",
        "X-Signature",
        "dsn",
        "credentials",
        "private_key",
        "encryption_key",
        "signing_key",
        "tenant_ref",
        "Tenant-Ref",
    ],
)
def test_value_under_a_sensitive_key_is_masked_at_any_depth(redactor, key):
    event = {"extra": {"outer": [{"inner": {key: "anything at all"}}]}}

    redacted = redactor.redact(event)

    assert redacted == {"extra": {"outer": [{"inner": {key: MASK}}]}}


def test_whole_structure_under_a_sensitive_key_is_masked(redactor):
    event = {"request": {"cookies": {"theme": "dark", "sessionid": "abc"}}}

    assert redactor.redact(event) == {"request": {"cookies": MASK}}


@pytest.mark.parametrize(
    "key", ["status_code", "postal_code", "state", "code", "keyboard", "author", "id"]
)
def test_ordinary_keys_are_kept(redactor, key):
    event = {"extra": {key: "kept"}}

    assert redactor.redact(event) == event


def test_oauth_code_and_state_are_masked_in_request_data_only(redactor):
    event = {
        "request": {
            "data": {"code": "oauth-code", "state": "oauth-state", "note": "hi"},
            "query_string": "code=oauth-code&state=oauth-state&page=2",
        },
        "extra": {"code": 500, "state": "running"},
    }

    assert redactor.redact(event) == {
        "request": {
            "data": {"code": MASK, "state": MASK, "note": "hi"},
            "query_string": f"code={MASK}&state={MASK}&page=2",
        },
        "extra": {"code": 500, "state": "running"},
    }


def test_query_string_keys_are_masked_like_any_other_key(redactor):
    event = {"request": {"query_string": "token=abc&q=shoes&api_key=k"}}

    assert redactor.redact(event) == {
        "request": {"query_string": f"token={MASK}&q=shoes&api_key={MASK}"}
    }


WHOLE_STRING = {
    "BEARER": f"Bearer {MASK}",
    "BASIC": f"Basic {MASK}",
    "DATABASE_URL": f"postgres://{MASK}@db.internal:5432/shop",
    "CACHE_URL": f"redis://{MASK}@cache.internal:6379/0",
    "ERROR_DSN": f"https://{MASK}@errors.example.com/7",
}
SHAPES = [
    pytest.param(secret, WHOLE_STRING.get(name, MASK), id=name)
    for name, secret in {
        **fakes.SHAPED,
        "extra pattern": "shop_ab12cd34",
        "setting value": fakes.SHAPELESS,
    }.items()
]


@pytest.mark.parametrize(("secret", "expected"), SHAPES)
def test_secret_shape_is_masked_alone_and_inside_longer_text(
    redactor, secret, expected
):
    event = {
        "logentry": {"formatted": secret},
        "exception": {"values": [{"value": f"could not use {secret} for the call"}]},
        "breadcrumbs": {"values": [{"message": f"sent ({secret})", "data": [secret]}]},
    }

    redacted = redactor.redact(event)

    assert secret not in repr(redacted)
    assert redacted["exception"]["values"][0]["value"].startswith("could not use ")
    assert redacted["exception"]["values"][0]["value"].endswith(" for the call")
    assert redacted["logentry"]["formatted"] == expected


def test_private_key_cut_short_is_masked_to_the_end(redactor):
    event = {"extra": {"note": f"key: {fakes.PEM_CUT_SHORT}"}}

    assert redactor.redact(event) == {"extra": {"note": f"key: {MASK}"}}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("token=abc123 sent", f"token={MASK} sent"),
        ("retry with password: hunter2", f"retry with password: {MASK}"),
        ('{"api_key": "abc", "page": 2}', f'{{"api_key": "{MASK}", "page": 2}}'),
        ("Cookie: sessionid=abc; theme=dark", f"Cookie: {MASK}; theme=dark"),
        (
            "GET /cb?code=abc&state=xyz&page=2",
            f"GET /cb?code={MASK}&state={MASK}&page=2",
        ),
        ("X-Api-Key: abc", f"X-Api-Key: {MASK}"),
        (f"authorization: {fakes.BASIC}", f"authorization: {MASK}"),
    ],
)
def test_named_secret_inside_text_is_masked(redactor, text, expected):
    assert redactor.redact({"logentry": {"formatted": text}}) == {
        "logentry": {"formatted": expected}
    }


@pytest.mark.parametrize(
    "text",
    [
        "order 1234567890123456 shipped",  # 16 digits that fail the Luhn check
        "took 1733790000000 ms",
        "status code=500 state=done",
        "no secrets here",
        "tokenizer loaded",
        "Basic authentication failed",
        "Bearer of bad news arrived",
        "https://shop.example.com/orders/7?page=2",
        "user@example.com",
    ],
)
def test_ordinary_text_is_kept(redactor, text):
    event = {"logentry": {"formatted": text}}

    assert redactor.redact(event) == event


def test_source_lines_stay_readable_but_lose_literals_and_shapes(redactor):
    frame = {
        "pre_context": [
            "def charge(order):",
            "    token = load_token(order)",
            "    password = settings.GATEWAY_PASSWORD",
            '    password = "hunter2-in-source"',
            "    options = {'api_key': 'key-in-source', 'retries': 3}",
        ],
        "context_line": f'    client = Client("{fakes.STRIPE_LIVE}")',
        "post_context": None,
        "vars": {"token": "abc", "order": "<Order 7>"},
    }
    event = {"exception": {"values": [{"stacktrace": {"frames": [frame]}}]}}

    redacted = redactor.redact(event)["exception"]["values"][0]["stacktrace"]["frames"]

    assert redacted == [
        {
            "pre_context": [
                "def charge(order):",
                "    token = load_token(order)",
                "    password = settings.GATEWAY_PASSWORD",
                f'    password = "{MASK}"',
                f"    options = {{'api_key': '{MASK}', 'retries': 3}}",
            ],
            "context_line": f'    client = Client("{MASK}")',
            "post_context": None,
            "vars": {"token": MASK, "order": "<Order 7>"},
        }
    ]


def test_installed_package_names_are_not_treated_as_keys(redactor):
    event = {"modules": {"python-secrets": "1.0", "django-session-timeout": "0.1"}}

    assert redactor.redact(event) == event


def test_non_string_values_and_structure_are_kept(redactor):
    event = {
        "level": "error",
        "timestamp": 1733790000.5,
        "extra": {"count": 3, "ratio": 0.5, "flag": True, "nothing": None},
        "tags": [["service", "shop-api"]],
    }

    assert redactor.redact(event) == event


def test_the_original_event_is_not_modified(redactor):
    event = {"extra": {"password": "pw", "items": [fakes.STRIPE_LIVE]}}
    original = copy.deepcopy(event)

    redactor.redact(event)

    assert event == original


def test_invalid_extra_pattern_fails_at_construction():
    with pytest.raises(Exception, match="unterminated|missing"):
        Redactor(extra_keys=[], extra_patterns=["("], secret_values=[])


@pytest.mark.filterwarnings("ignore:Overriding setting DATABASES")
def test_setting_secrets_are_collected_by_name(settings):
    settings.SECRET_KEY = "django-secret-key-value"
    settings.SECRET_KEY_FALLBACKS = ["older-secret-key-value"]
    settings.FIELD_ENCRYPTION_KEY = SETTING_SECRET
    settings.PAYMENT_API_TOKEN = "payment-token-value"
    settings.SHORT_TOKEN = "short"
    settings.DATABASES = {
        "default": {"ENGINE": "x", "NAME": "shopdatabase", "PASSWORD": "db-password-1"}
    }
    settings.CACHES = {
        "default": {
            "BACKEND": "x",
            "KEY_PREFIX": "shop-api-prod",
            "OPTIONS": {"password": "cache-password-1"},
        }
    }
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.PBKDF2PasswordHasher"]
    settings.SERVICE_ACCOUNT = {"private_key": "service-private-key", "email": "x@y.z"}
    settings.KEYS_BY_TENANT = {"blue": {"anything": "nested-under-a-key-name"}}

    collected = collect_setting_secrets()

    assert collected >= {
        "django-secret-key-value",
        "older-secret-key-value",
        SETTING_SECRET,
        "payment-token-value",
        "db-password-1",
        "cache-password-1",
        "service-private-key",
        "nested-under-a-key-name",
    }
    assert collected.isdisjoint(
        {
            "short",
            "shopdatabase",
            "shop-api-prod",
            "django.contrib.auth.hashers.PBKDF2PasswordHasher",
            "x@y.z",
        }
    )


def test_collecting_setting_secrets_raises_no_deprecation_warnings(recwarn):
    collect_setting_secrets()

    assert [str(warning.message) for warning in recwarn] == []
