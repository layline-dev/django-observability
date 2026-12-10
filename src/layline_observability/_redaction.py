"""Removes secrets from an error event before it leaves the process.

Three layers, applied to the whole event:

1. Key names. A value stored under a sensitive name is masked, at any depth.
2. Shapes. Text that looks like a credential is masked wherever it appears,
   including inside a longer string.
3. Setting values. The exact values of the project's secret settings are
   masked wherever they appear.

This catches the names, shapes and values listed here. It cannot recognize a
secret that has none of the three.
"""

import re
import warnings
from collections.abc import Callable, Iterable, Iterator
from typing import Any
from urllib.parse import unquote_plus

from django.conf import settings as django_settings

# The same placeholder the SDK and Sentry-compatible servers use.
MASK = "[Filtered]"

# Matched as case-insensitive substrings, with "-" and "_" interchangeable.
SENSITIVE_KEYS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "session",
    "csrf",
    "signature",
    "dsn",
    "credential",
    "private_key",
    "encryption_key",
    "signing_key",
)

# An OAuth callback carries its secrets in parameters named "code" and
# "state". Those names are far too common to mask everywhere, so they are
# masked only as request parameters.
REQUEST_PARAMETER_KEYS = frozenset({"code", "state"})

# (pattern, replacement) for text that is a credential whatever surrounds it.
SECRET_SHAPES: tuple[tuple[str, str], ...] = (
    # Authorization header values. The lookahead skips ordinary prose such as
    # "basic authentication".
    (
        r"\b(Bearer|Basic)\s+(?=[A-Za-z._~+/=-]*[A-Z0-9])[A-Za-z0-9._~+/=-]{8,}",
        rf"\1 {MASK}",
    ),
    # JSON Web Tokens.
    (r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*", MASK),
    # Credentials in a URL: database, cache and broker URLs, and DSNs.
    (r"\b([A-Za-z][A-Za-z0-9+.-]*://)[^/\s@\"']+@", rf"\1{MASK}@"),
    # Stripe secret, restricted and webhook keys.
    (r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{10,}", MASK),
    (r"\bwhsec_[A-Za-z0-9]{10,}", MASK),
    # SendGrid.
    (r"\bSG\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}", MASK),
    # Notion.
    (r"\bsecret_[A-Za-z0-9]{20,}", MASK),
    (r"\bntn_[A-Za-z0-9]{20,}", MASK),
    # OpenRouter, OpenAI and other "sk-" API keys.
    (r"\bsk-[A-Za-z0-9_-]{20,}", MASK),
    # AWS access key IDs. The secret key beside one has no shape of its own
    # and is caught by its name.
    (r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b", MASK),
    # Google OAuth access and refresh tokens, and API keys.
    (r"\bya29\.[A-Za-z0-9._-]{10,}", MASK),
    (r"\b1//[A-Za-z0-9_-]{20,}", MASK),
    (r"\bAIza[A-Za-z0-9_-]{35,}", MASK),
    # Dropbox.
    (r"\bsl\.[A-Za-z0-9_-]{20,}", MASK),
    # PEM private keys, including one cut short by a length limit.
    (
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
        r"[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",
        MASK,
    ),
)

# 13 to 19 digits, optionally grouped. Masked only if the Luhn check passes.
CARD_NUMBER = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)")

# A setting whose name contains one of these holds a secret.
SECRET_SETTING_WORDS = ("KEY", "SECRET", "TOKEN", "PASSWORD")
# Except these, which hold names and import paths that appear in ordinary
# events. Masking those would hide the wrong text everywhere.
NOT_SECRET_SETTINGS = frozenset(
    {
        "AUTH_PASSWORD_VALIDATORS",
        "CACHE_MIDDLEWARE_KEY_PREFIX",
        "KEY_FUNCTION",
        "KEY_PREFIX",
        "PASSWORD_HASHERS",
        "REDACT_KEYS",
    }
)
# Shorter values are left alone: masking every "test" or "1234" in every
# event would hide far more than it protects.
SHORTEST_SECRET_SETTING = 8

SOURCE_LINE_KEYS = frozenset({"pre_context", "context_line", "post_context"})


class Redactor:
    """Masks secrets in an event, returning a new event."""

    def __init__(
        self,
        *,
        extra_keys: Iterable[str],
        extra_patterns: Iterable[str],
        secret_values: Iterable[str],
    ) -> None:
        self._keys = tuple(_normalize(key) for key in (*SENSITIVE_KEYS, *extra_keys))
        replacements: list[tuple[re.Pattern[str], str | Callable[[re.Match[str]], str]]]
        replacements = []
        values = sorted(set(secret_values), key=len, reverse=True)
        if values:
            exact = "|".join(re.escape(value) for value in values)
            replacements.append((re.compile(exact), MASK))
        replacements += [
            (re.compile(pattern), replacement) for pattern, replacement in SECRET_SHAPES
        ]
        replacements.append((CARD_NUMBER, _mask_card_number))
        replacements += [(re.compile(pattern), MASK) for pattern in extra_patterns]
        self._shapes = replacements

        names = "|".join(re.escape(key).replace("_", "[_-]?") for key in self._keys)
        # name = value, name: value and "name": "value", as found in log
        # lines, headers, form bodies and printed dicts.
        self._named_in_text = re.compile(
            rf"""(?ix)
            (?P<name> [\w-]* (?:{names}) [\w-]* ["']? \s* [=:] \s* ["']? )
            (?P<value> (?: (?:Bearer|Basic|Token) \s+ )? [^\s&;,"']+ )
            """
        )
        # In source code only a quoted literal is a value: `token = "abc"` is
        # masked, `token = load_token(order)` is code and stays readable.
        self._named_literal_in_source = re.compile(
            rf"""(?ix)
            (?P<name> [\w-]* (?:{names}) [\w-]* ["']? \s* [=:] \s* [rbfu]{{0,2}} )
            (?P<quote> ["'] ) [^"']+ (?P=quote)
            """
        )
        self._request_parameter_in_text = re.compile(
            rf"([?&](?:{'|'.join(sorted(REQUEST_PARAMETER_KEYS))})=)[^&\s#\"']+"
        )

    def redact(self, event: dict[str, Any]) -> dict[str, Any]:
        redacted = {}
        for key, value in event.items():
            if key == "modules":
                # Installed package names and versions: names here are data,
                # not field names, and none of it is secret.
                redacted[key] = value
            elif key == "request" and isinstance(value, dict):
                redacted[key] = self._redact_request(value)
            elif key in ("exception", "threads"):
                redacted[key] = self._walk(value, in_stacktrace=True)
            else:
                redacted[key] = self._walk(value)
        return redacted

    def _redact_request(self, request: dict[str, Any]) -> dict[str, Any]:
        redacted = {}
        for key, value in request.items():
            if key == "query_string" and isinstance(value, str):
                redacted[key] = self._redact_query_string(value)
            elif key == "data":
                redacted[key] = self._walk(value, also_mask=REQUEST_PARAMETER_KEYS)
            else:
                redacted[key] = self._walk({key: value})[key]
        return redacted

    def _redact_query_string(self, query_string: str) -> str:
        pairs = []
        for pair in query_string.split("&"):
            name, separator, _ = pair.partition("=")
            if separator and self._is_sensitive(
                unquote_plus(name), REQUEST_PARAMETER_KEYS
            ):
                pairs.append(f"{name}={MASK}")
            else:
                pairs.append(self._redact_shapes(pair))
        return "&".join(pairs)

    def _walk(
        self,
        value: Any,
        *,
        also_mask: frozenset[str] = frozenset(),
        in_stacktrace: bool = False,
    ) -> Any:
        if isinstance(value, str):
            return self._redact_text(value)
        if isinstance(value, dict):
            redacted = {}
            for key, item in value.items():
                if isinstance(key, str) and self._is_sensitive(key, also_mask):
                    redacted[key] = MASK
                elif in_stacktrace and key in SOURCE_LINE_KEYS:
                    redacted[key] = self._redact_source(item)
                else:
                    redacted[key] = self._walk(
                        item, also_mask=also_mask, in_stacktrace=in_stacktrace
                    )
            return redacted
        if isinstance(value, (list, tuple)):
            return [
                self._walk(item, also_mask=also_mask, in_stacktrace=in_stacktrace)
                for item in value
            ]
        return value

    def _is_sensitive(self, key: str, also_mask: frozenset[str]) -> bool:
        normalized = _normalize(key)
        return normalized in also_mask or any(term in normalized for term in self._keys)

    def _redact_source(self, lines: Any) -> Any:
        """Mask literals and shapes in source lines, and leave the code readable."""
        if isinstance(lines, str):
            lines = self._named_literal_in_source.sub(
                rf"\g<name>\g<quote>{MASK}\g<quote>", lines
            )
            return self._redact_shapes(lines)
        if isinstance(lines, list):
            return [self._redact_source(line) for line in lines]
        return lines

    def _redact_text(self, text: str) -> str:
        text = self._named_in_text.sub(rf"\g<name>{MASK}", text)
        text = self._request_parameter_in_text.sub(rf"\g<1>{MASK}", text)
        return self._redact_shapes(text)

    def _redact_shapes(self, text: str) -> str:
        for pattern, replacement in self._shapes:
            text = pattern.sub(replacement, text)
        return text


def collect_setting_secrets() -> set[str]:
    """The values of the project's secret settings, found by setting name."""
    secrets: set[str] = set()
    # Reading every setting includes deprecated ones the project never set.
    # Their deprecation warnings would blame the project for this read.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for name in dir(django_settings):
            if name.isupper():
                secrets.update(_secrets_under(name, getattr(django_settings, name)))
    return secrets


def _secrets_under(
    name: object, value: Any, named_secret: bool = False
) -> Iterator[str]:
    if isinstance(name, str):
        if name.upper() in NOT_SECRET_SETTINGS:
            return
        named_secret = named_secret or any(
            word in name.upper() for word in SECRET_SETTING_WORDS
        )
    if isinstance(value, str):
        if named_secret and len(value) >= SHORTEST_SECRET_SETTING:
            yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _secrets_under(key, item, named_secret)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _secrets_under(None, item, named_secret)


def _normalize(key: str) -> str:
    return key.lower().replace("-", "_")


def _mask_card_number(match: re.Match[str]) -> str:
    digits = [int(character) for character in match[0] if character.isdigit()]
    for index in range(len(digits) - 2, -1, -2):
        doubled = digits[index] * 2
        digits[index] = doubled - 9 if doubled > 9 else doubled
    return MASK if sum(digits) % 10 == 0 else match[0]
