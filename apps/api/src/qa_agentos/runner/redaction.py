"""Finds credential values in text and replaces them.

Used twice: by the engines in the runner, and by the worker on everything it gets from the runner. It finds
a value as it is and in the usual encodings, but not one that the target cut, hashed or encoded differently.
"""

from __future__ import annotations

import base64
import html
import json
import re
from typing import Iterator, List, Optional, Sequence, Tuple
from urllib.parse import quote, quote_plus

from qa_agentos.execution_contracts import CredentialKind, ExecutionCredential

PLACEHOLDER = "[REDACTED_CREDENTIAL]"

#: Names rather than secrets. Short ones are common words ("qa"), so those stay readable.
_NAME_FIELDS = frozenset({"username", "client_id"})
_MIN_NAME_LENGTH = 4
_PAIRS = {
    CredentialKind.BASIC: ("username", "password"),
    CredentialKind.LOGIN_FORM: ("username", "password"),
    CredentialKind.OAUTH2_CLIENT: ("client_id", "client_secret"),
}


def _encodings(value: str) -> Iterator[str]:
    yield value
    yield html.escape(value)
    for ascii_only in (True, False):
        yield json.dumps(value, ensure_ascii=ascii_only)[1:-1]
    for quoted in (quote(value), quote(value, safe=""), quote_plus(value)):
        yield quoted
        yield re.sub(r"%[0-9A-F]{2}", lambda match: match[0].lower(), quoted)
    for charset in ("utf-8", "latin-1"):
        try:
            raw = value.encode(charset)
        except UnicodeEncodeError:
            continue
        for encoded in (base64.b64encode(raw).decode(), base64.urlsafe_b64encode(raw).decode()):
            yield encoded
            yield encoded.rstrip("=")


def secret_pattern(values: Sequence[str]) -> Optional[re.Pattern[str]]:
    forms = sorted({form for value in values for form in _encodings(value)}, key=len, reverse=True)
    return re.compile("|".join(map(re.escape, forms))) if forms else None


def secret_values(credentials: Sequence[ExecutionCredential]) -> Tuple[List[str], List[str]]:
    """Everything to remove from messages, and the part of it that is really secret."""
    names: List[str] = []
    secrets: List[str] = []
    for credential in credentials:
        values = {field: secret.get_secret_value() for field, secret in credential.values.items()}
        secrets += [value for field, value in values.items() if field not in _NAME_FIELDS]
        names += [value for field, value in values.items() if field in _NAME_FIELDS and len(value) >= _MIN_NAME_LENGTH]
        if credential.kind in _PAIRS:
            secrets.append(":".join(values[field] for field in _PAIRS[credential.kind]))
    return names + secrets, secrets


class Redactor:
    """Also knows secrets that appear during the tests, such as access tokens. The worker never learns those,
    so the engine must clean everything it reports."""

    def __init__(self, credentials: Sequence[ExecutionCredential]) -> None:
        self._values = secret_values(credentials)[0]
        self._pattern = secret_pattern(self._values)

    def add(self, secret: str) -> None:
        if secret not in self._values:
            self._values.append(secret)
            self._pattern = secret_pattern(self._values)

    def clean(self, text: str) -> str:
        return self._pattern.sub(PLACEHOLDER, text) if self._pattern else text
