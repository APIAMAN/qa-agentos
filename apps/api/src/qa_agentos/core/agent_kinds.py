"""Agent kinds: what an agent's ``kind`` may be. It selects the worker pool and the execution graph."""

from __future__ import annotations

from typing import Any, FrozenSet, Mapping, Optional

GENERIC_REACT = "generic_react"
API_TEST = "api_test"
BROWSER_TEST = "browser_test"

#: Kinds that plan tests, run them against a target and report a verdict (runtime/testruns).
TEST_RUN_KINDS: FrozenSet[str] = frozenset({API_TEST, BROWSER_TEST})
AGENT_KINDS: FrozenSet[str] = TEST_RUN_KINDS | {GENERIC_REACT}

#: Input field of a test run that holds a ready plan. The run then needs no planning and no model.
SAVED_PLAN_INPUT = "saved_plan"
#: Input field that names a saved test suite. Its plan is loaded when the run starts.
SUITE_INPUT = "suite_id"


def kind_of_run(resolved_agent: Optional[Mapping[str, Any]]) -> str:
    """Kind from the agent snapshot of a run. Runs created before it was recorded are generic."""
    return str((resolved_agent or {}).get("kind") or GENERIC_REACT)


def needs_model(kind: str, input_payload: Optional[Mapping[str, Any]]) -> bool:
    payload = input_payload or {}
    has_plan = payload.get(SAVED_PLAN_INPUT) is not None or payload.get(SUITE_INPUT) is not None
    return not (kind in TEST_RUN_KINDS and has_plan)
