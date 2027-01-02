"""The smallest possible engine, to test the platform: sends requests and compares the status code.

Plan body: ``{"cases": [{"id", "method", "url", "status", "credential"?}]}``. Off unless
``RUNNER_ENABLE_PROBE`` is set.
"""

from __future__ import annotations

from typing import Any

from qa_agentos.execution_contracts import (
    AssertionResult,
    CaseFailure,
    CaseResult,
    CaseStatus,
    CredentialKind,
    ExecutionRequest,
    FailureCategory,
)
from qa_agentos.runner.engine import Report
from qa_agentos.runner.target import RequestFailed, TargetClient


async def run_probe(request: ExecutionRequest, client: TargetClient, report: Report) -> None:
    tokens = {
        c.name: c.values["token"].get_secret_value() for c in request.credentials if c.kind is CredentialKind.BEARER
    }
    cases: Any = request.plan.body["cases"]
    for case in cases:
        headers = {"Authorization": f"Bearer {tokens[case['credential']]}"} if case.get("credential") else None
        try:
            response = await client.send(case["method"], case["url"], headers=headers)
        except RequestFailed as exc:
            report(CaseResult(case_id=case["id"], status=CaseStatus.ERROR, duration_ms=0, failure=exc.failure))
            continue
        ok = response.status == case["status"]
        message = f"expected {case['status']}, got {response.status}: {response.body[:200].decode('utf-8', 'replace')}"
        report(
            CaseResult(
                case_id=case["id"],
                status=CaseStatus.PASSED if ok else CaseStatus.FAILED,
                duration_ms=response.duration_ms,
                assertions=(AssertionResult(assertion_id="status", passed=ok, message="" if ok else message),),
                failure=None if ok else CaseFailure(category=FailureCategory.ASSERTION, message=message),
            )
        )
