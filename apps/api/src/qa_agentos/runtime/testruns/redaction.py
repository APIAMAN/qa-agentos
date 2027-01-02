"""Removes credential values from a runner's result before it is stored or published.

The second line of defence: runners must not report them in the first place.
"""

from __future__ import annotations

from typing import Optional, Sequence

from qa_agentos.execution_contracts import (
    ContractError,
    ContractErrorCode,
    ExecutionCredential,
    ExecutionRequest,
    ExecutionResult,
)
from qa_agentos.execution_contracts.request import MAX_ARTIFACT_BYTES
from qa_agentos.runner.redaction import PLACEHOLDER, secret_pattern, secret_values

MAX_MESSAGE = 2000

#: In an identifier a short password such as "test" is most likely a coincidence.
_MIN_LENGTH_IN_IDENTIFIER = 8


def clean_text(text: str, credentials: Sequence[ExecutionCredential], max_bytes: int = MAX_ARTIFACT_BYTES) -> Optional[str]:
    """A text file without credential values, or ``None`` if the placeholders make it larger than allowed."""
    pattern = secret_pattern(secret_values(credentials)[0])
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
    everything, secrets = secret_values(request.credentials)
    pattern = secret_pattern(everything)
    if pattern is None:
        return result

    def clean(text: str) -> str:
        return pattern.sub(PLACEHOLDER, text)[:MAX_MESSAGE]

    in_identifiers = secret_pattern([secret for secret in secrets if len(secret) >= _MIN_LENGTH_IN_IDENTIFIER])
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
