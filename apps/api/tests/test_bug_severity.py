"""Bug severity is decided by code from the facts the model reports (output transform ``bug_severity``)."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, Dict, Optional
from unittest.mock import patch

import pytest
import yaml
from qa_agentos.models.domain import Run
from qa_agentos.modules.bugs.severity import severity_from_facts
from qa_agentos.modules.bugs.tools import LOG_PARSE_IMPLEMENTATION, make_log_parse
from qa_agentos.modules.runs.dispatcher import InlineDispatcher
from qa_agentos.modules.runs.output import run_output_transform
from qa_agentos.registry.loader import find_registry_root
from qa_agentos.runtime.executor import OutputTransform, RunExecutionResult, RunExecutor
from qa_agentos.runtime.gateway.resolution import ModelResolver, ProviderPolicy
from qa_agentos.workers.main import execute_agent_run
from sqlalchemy.ext.asyncio import AsyncSession
from test_bug_analyzer import FACTS, _scripted_gateway, _session_factory, model_report_for, seed_bug_analyzer_run
from test_report_export import FakeStorage

DATASETS = find_registry_root() / "evals" / "datasets" / "bug-analyzer"


@pytest.mark.parametrize(
    "harm, flow, outcome, errors, severity",
    [
        ("none", "core", "failed", 1, "high"),
        ("none", "non_core", "failed", 1, "medium"),
        ("none", "core", "reduced", 5, "medium"),
        ("none", "core", "slow", 2, "medium"),
        ("none", "core", "worked", 1, "medium"),
        ("none", "non_core", "worked", 0, "low"),
        ("none", "core", "failed", 0, "low"),  # the parser found no error, whatever the model says
        ("none", "core", "failed", None, "high"),  # no log was parsed: unknown is not zero
        ("none", "non_core", "worked", None, "medium"),
        # Serious harm always wins: over a fallback, a side feature, and a log with only warnings.
        ("security_exposed", "core", "reduced", 1, "critical"),
        ("security_exposed", "non_core", "worked", 0, "critical"),
        ("core_service_down", "core", "failed", 3, "critical"),
        ("data_lost_or_corrupted", "core", "worked", 1, "critical"),
        ("payments_not_processed", "core", "failed", 3, "critical"),
    ],
)
def test_severity_rules(harm: str, flow: str, outcome: str, errors: Optional[int], severity: str) -> None:
    assert severity_from_facts({"urgent_harm": harm, "user_flow": flow, "user_outcome": outcome}, errors) == severity


@pytest.mark.parametrize("version, count", [("v3", 16), ("holdout-v1", 8), ("holdout-v2", 8)])
def test_rules_reach_every_labeled_severity_from_the_right_facts(version: str, count: int) -> None:
    cases = yaml.safe_load((DATASETS / version / "dataset.yaml").read_text(encoding="utf-8"))["cases"]
    reference = json.loads((DATASETS / version / "reference_outputs.json").read_text(encoding="utf-8"))["outputs"]
    assert len(cases) == count
    for case in cases:
        expected = case["expected"]
        assert severity_from_facts(reference[case["id"]], expected["error_count"]) == expected["severity"], case["id"]


def test_active_prompt_defines_every_allowed_answer() -> None:
    root = find_registry_root()
    agent = yaml.safe_load((root / "agents" / "bug-analyzer.yaml").read_text(encoding="utf-8"))
    prompt = (root / agent["prompt_file"]).read_text(encoding="utf-8")
    assert f"(v{agent['version']})" in prompt.splitlines()[0]
    for field in ("category", "urgent_harm", "user_outcome"):
        for value in agent["output_schema"]["properties"][field]["enum"]:
            assert f"  - `{value}`: " in prompt, (field, value)


async def _execute(db: AsyncSession, case_id: str, transform: Optional[OutputTransform], **out: Any) -> tuple[Run, RunExecutionResult]:
    storage = FakeStorage()
    run, art = await seed_bug_analyzer_run(db, storage, case_id)
    call = {"tool_calls": [{"tool": "log.parse", "version": "1.0.0", "input_data": {"artifact_id": str(art.id)}}]}
    executor = RunExecutor(
        db,
        _scripted_gateway([call, model_report_for(case_id, **out)], []),
        model_resolver=ModelResolver(ProviderPolicy(allowed_providers=frozenset({"mock"}), environment="test")),
        tool_implementations={LOG_PARSE_IMPLEMENTATION: make_log_parse(_session_factory(db))},
        output_transform=transform,
    )
    with patch("qa_agentos.modules.bugs.tools.get_storage_client", return_value=storage):
        result = await executor.execute_run(run)
    await db.refresh(run)
    return run, result


@pytest.mark.asyncio
@pytest.mark.parametrize("case_id, severity", [("07-payment-go-panic", "critical"), ("14-pricing-typeerror-jsonl", "medium"), ("13-empty", "low")])
async def test_run_stores_facts_and_severity(pg_session: AsyncSession, case_id: str, severity: str) -> None:
    run, result = await _execute(pg_session, case_id, run_output_transform)
    assert result.status == "succeeded", result
    assert run.output_payload == result.output_payload and run.output_payload["severity"] == severity
    assert all(run.output_payload[f] == model_report_for(case_id)[f] for f in FACTS)


@pytest.mark.asyncio
async def test_error_count_comes_from_the_parser(pg_session: AsyncSession) -> None:
    """A model that calls a clean log a core failure does not raise its severity."""
    _, result = await _execute(pg_session, "11-deprecation-warnings", run_output_transform, user_flow="core", user_outcome="failed")
    assert result.status == "succeeded" and (result.output_payload or {})["severity"] == "low"


async def _broken(db: AsyncSession, run: Run, output: Dict[str, Any], names: Any) -> Dict[str, Any]:
    raise KeyError("boom")


@pytest.mark.asyncio
@pytest.mark.parametrize("transform", [None, _broken])
async def test_run_fails_when_severity_cannot_be_added(pg_session: AsyncSession, transform: Optional[OutputTransform]) -> None:
    run, result = await _execute(pg_session, "01-checkout-keyerror", transform)
    assert result.status == run.status == "failed" and result.error_code == "OUTPUT_TRANSFORM_FAILED"
    assert run.output_payload is None  # never stored without a severity
    assert run.tokens_input > 0  # usage is still recorded


@pytest.mark.asyncio
async def test_unknown_transform_is_an_error(pg_session: AsyncSession) -> None:
    with pytest.raises(ValueError, match="Unknown output transform: nope"):
        await run_output_transform(pg_session, Run(), {}, ["nope"])


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["worker", "inline"])
async def test_worker_and_inline_dispatcher_add_the_severity(pg_session: AsyncSession, entry: str) -> None:
    storage = FakeStorage()
    run, art = await seed_bug_analyzer_run(pg_session, storage, "07-payment-go-panic")
    await pg_session.commit()
    call = {"tool_calls": [{"tool": "log.parse", "version": "1.0.0", "input_data": {"artifact_id": str(art.id)}}]}
    client = _scripted_gateway([call, model_report_for("07-payment-go-panic")], [])
    resolver = ModelResolver(ProviderPolicy(allowed_providers=frozenset({"mock"}), environment="test"))
    factory = _session_factory(pg_session)

    @asynccontextmanager
    async def no_checkpointer() -> Any:
        yield None

    with patch("qa_agentos.modules.bugs.tools.get_storage_client", return_value=storage):
        if entry == "worker":
            await execute_agent_run(
                {"run_id": str(run.id)},
                SimpleNamespace(attempt_number=1, workflow_run_id=None),
                session_factory=factory,
                litellm_client=client,
                model_resolver=resolver,
                checkpointer_factory=no_checkpointer,
                output_sink=None,
            )
        else:
            await InlineDispatcher(factory, client, model_resolver=resolver)._execute_run_worker(run.id)
    await pg_session.refresh(run)
    assert run.status == "succeeded", (run.error_code, run.error_message)
    assert run.output_payload["severity"] == "critical"
