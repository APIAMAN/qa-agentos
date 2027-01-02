"""Removes credential values from a runner's result before it is stored or published.

The second line of defence: runners must not report them in the first place. It finds a value as it is
and in the usual encodings, but not one that the target cut, hashed or encoded in another way.
"""

from __future__ import annotations

import base64
import html
import json
import re
from typing import Iterator, List, Optional, Sequence, Tuple
from urllib.parse import quote, quote_plus

from qa_agentos.execution_contracts import (
    ContractError,
    ContractErrorCode,
    CredentialKind,
    ExecutionCredential,
    ExecutionRequest,
    ExecutionResult,
)
from qa_agentos.execution_contracts.request import MAX_ARTIFACT_BYTES

PLACEHOLDER = "[REDACTED_CREDENTIAL]"
MAX_MESSAGE = 2000

#: Names rather than secrets. Short ones are common words ("qa"), so those stay readable.
_NAME_FIELDS = frozenset({"username", "client_id"})
_MIN_NAME_LENGTH = 4
#: In an identifier a short password such as "test" is most likely a coincidence.
_MIN_LENGTH_IN_IDENTIFIER = 8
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


def _pattern(values: Sequence[str]) -> Optional[re.Pattern[str]]:
    forms = sorted({form for value in values for form in _encodings(value)}, key=len, reverse=True)
    return re.compile("|".join(map(re.escape, forms))) if forms else None


def _values(credentials: Sequence[ExecutionCredential]) -> Tuple[List[str], List[str]]:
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


def clean_text(text: str, credentials: Sequence[ExecutionCredential], max_bytes: int = MAX_ARTIFACT_BYTES) -> Optional[str]:
    """A text file without credential values, or ``None`` if the placeholders make it larger than allowed."""
    pattern = _pattern(_values(credentials)[0])
    if pattern is None:
        return text
    # Measured first: replacing a very short password everywhere could fill the memory.
    found = sum(1 for _ in pattern.finditer(text))
    if len(text.encode("utf-8")) + found * len(PLACEHOLDER) > max_bytes:
        return None
    return pattern.sub(PLACEHOLDER, text)


def redact_result(result: ExecutionResult, request: ExecutionRequest) -> ExecutionResult:
    """The result without credential values.

    Messages are cleaned. Identifiers cannot be, so a result that carries a secret in one is refused
    with :class:`ContractError`, unless the plan already contained that text.
    """
    everything, secrets = _values(request.credentials)
    pattern = _pattern(everything)
    if pattern is None:
        return result

    def clean(text: str) -> str:
        return pattern.sub(PLACEHOLDER, text)[:MAX_MESSAGE]

    in_identifiers = _pattern([secret for secret in secrets if len(secret) >= _MIN_LENGTH_IN_IDENTIFIER])
    if in_identifiers is not None:
        planned = request.plan.model_dump_json()
        identifiers = [artifact.name for artifact in result.artifacts]
        identifiers += [artifact.content_type for artifact in result.artifacts]
        identifiers += [artifact.case_id for artifact in result.artifacts if artifact.case_id]
        identifiers += [case.case_id for case in result.cases]
        identifiers += [assertion.assertion_id for case in result.cases for assertion in case.assertions]
        identifiers += [result.error.code] if result.error else []
        if any(match[0] not in planned for text in identifiers for match in in_identifiers.finditer(text)):
            raise ContractError(ContractErrorCode.RESULT_MISMATCH, "an identifier in the result contains a credential value", [])

    return result.model_copy(
        update={
            "cases": tuple(
                case.model_copy(
                    update={
                        "assertions": tuple(a.model_copy(update={"message": clean(a.message)}) for a in case.assertions),
                        "failure": case.failure and case.failure.model_copy(update={"message": clean(case.failure.message)}),
                    }
                )
                for case in result.cases
            ),
            "error": result.error and result.error.model_copy(update={"message": clean(result.error.message)}),
        }
    )
