"""Test results as JUnit XML, which most CI systems can show."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Sequence

from qa_agentos.modules.test_results.schemas import CaseResultStatus, CaseView, ExecutionView

#: Characters that XML 1.0 cannot hold, not even escaped.
_NOT_ALLOWED = re.compile("[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_PASSED = (CaseResultStatus.PASSED, CaseResultStatus.PASSED_WITH_REPAIR)


def _clean(text: str) -> str:
    return _NOT_ALLOWED.sub("\ufffd", text)


def junit_xml(execution: ExecutionView, cases: Sequence[CaseView]) -> bytes:
    """A case without a clear outcome is an ``error``, so an incomplete run never looks like a pass."""
    failures = sum(case.status == CaseResultStatus.FAILED for case in cases)
    skipped = sum(case.status == CaseResultStatus.SKIPPED for case in cases)
    errors = sum(case.status not in (*_PASSED, CaseResultStatus.FAILED, CaseResultStatus.SKIPPED) for case in cases)
    counts = {"tests": str(len(cases)), "failures": str(failures), "errors": str(errors), "skipped": str(skipped)}
    total = sum(case.duration_ms or 0 for case in cases) / 1000
    root = ET.Element("testsuites", {**counts, "time": f"{total:.3f}"})
    suite = ET.SubElement(
        root, "testsuite",
        {"name": _clean(execution.target_name), **counts, "time": f"{total:.3f}", "timestamp": execution.started_at.isoformat()},
    )  # fmt: skip
    for case in cases:
        name = f"{case.case_id}: {case.title}"
        element = ET.SubElement(
            suite, "testcase",
            {"classname": _clean(f"{execution.engine}.{case.case_id.partition('.')[0]}"), "name": _clean(name), "time": f"{(case.duration_ms or 0) / 1000:.3f}"},
        )  # fmt: skip
        if case.status in _PASSED:
            continue
        failure = case.failure or {}
        kind = {CaseResultStatus.FAILED.value: "failure", CaseResultStatus.SKIPPED.value: "skipped"}.get(case.status, "error")
        message = str(failure.get("message") or ("No outcome was reported." if kind == "error" else ""))
        outcome = ET.SubElement(element, kind, {"message": _clean(message)[:500]})
        if kind != "skipped":
            outcome.set("type", _clean(str(failure.get("category") or case.status)))
            failed = [f"{a['assertion_id']}: {a['message']}" for a in case.assertions if not a["passed"]]
            outcome.text = _clean("\n".join([message, *failed]))
    document: bytes = ET.tostring(root, encoding="utf-8")
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + document
