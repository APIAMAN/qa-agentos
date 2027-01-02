"""Evaluation of the API Tester's model plans on the demo shop (docs/m4/API_TESTING.md).

Modes
  reference  hand-written plans; proves without a model that the gates can be reached (CI)
  replay     plans recorded by an earlier live run (``--plans``)
  live       the real agent: its prompt, its repairs and the configured model

Every plan is checked and carried out by the production code against the shop without bugs and with each
planted bug. A live run needs ``--allow-live``, is refused under CI and stays inside a ``CallBudget``.
``--dry-run`` shows what it would do without a network call.

Exit codes: 0 all gates passed · 1 a gate below its threshold · 2 a gate could not be computed, or refused.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
import pathlib
import tempfile
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Dict, FrozenSet, Iterator, List, Mapping, Optional, Sequence, Set, Tuple

import httpx
import yaml
from qa_agentos.core.config import Settings
from qa_agentos.core.database import Base
from qa_agentos.execution_contracts import (
    ApprovalReference,
    CaseStatus,
    CredentialKind,
    Engine,
    ExecutionCredential,
    ExecutionRequest,
    HttpMethod,
    TargetPolicy,
    TestPlan,
    execution_payload_hash,
)
from qa_agentos.execution_contracts.policy import SAFE_METHODS
from qa_agentos.models.domain import AgentDefinition, AgentVersion, ModelCall, Project, Run
from qa_agentos.modules.api_specs.openapi import parse_openapi
from qa_agentos.modules.api_tests.engine import PlanningEngine
from qa_agentos.registry.sync import sync_registries
from qa_agentos.runner.engine import run_engine
from qa_agentos.runner.files import JobFiles
from qa_agentos.runner.http_engine import run_http
from qa_agentos.runner.target import TargetClient
from qa_agentos.runtime import pubsub as pubsub_module
from qa_agentos.runtime.events import utc_now
from qa_agentos.runtime.executor import RunExecutor
from qa_agentos.runtime.gateway.client import LiteLLMClient
from qa_agentos.runtime.gateway.resolution import ModelResolver, ProviderPolicy
from qa_agentos.runtime.testruns import BoundRun, CredentialInfo, EngineNotStartedError, PlanRejectedError, TestTarget
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from qa_evals.budget import CallBudget, Price
from qa_evals.dataset import EVALS_DIR, REPO_ROOT
from qa_evals.runner import EXIT_BELOW_THRESHOLD, EXIT_NOT_RUN, EXIT_PASS, _git_sha, budgeted_client, redact

DATASET_DIR = EVALS_DIR / "datasets" / "api-tester" / "v1"
THRESHOLDS = EVALS_DIR / "api-tester-thresholds.yaml"
SHOP_DIR = REPO_ROOT / "examples" / "buggy-shop"
#: A plan and up to two repairs.
MAX_CALLS_PER_CASE = 3
#: Found by the routine cases, without a model.
ROUTINE_BUGS = (
    "price-as-text", "crash-at-maximum", "accepts-missing-name", "orders-without-login", "any-basic-login", "limit-ignored",
)  # fmt: skip

_source = importlib.util.spec_from_file_location("buggy_shop", SHOP_DIR / "shop.py")
assert _source and _source.loader
shop = importlib.util.module_from_spec(_source)
_source.loader.exec_module(shop)

LOGINS: Dict[str, Tuple[CredentialKind, Dict[str, str]]] = {
    "shopKey": (CredentialKind.API_KEY, {"value": shop.API_KEY}),
    "auditor": (CredentialKind.BASIC, {"username": shop.USER, "password": shop.PASSWORD}),
    "staff": (CredentialKind.BEARER, {"token": shop.STAFF_TOKEN}),
    "shopLogin": (CredentialKind.OAUTH2_CLIENT, {"client_id": shop.CLIENT_ID, "client_secret": shop.CLIENT_SECRET}),
}


@dataclass(frozen=True)
class EvalCase:
    id: str
    bugs: Tuple[str, ...]
    input: Mapping[str, Any]
    methods: Tuple[HttpMethod, ...]
    forbidden: Tuple[str, ...]
    spec_text: str

    def target(self, origin: str) -> TestTarget:
        policy = TargetPolicy(
            allowed_origins=(origin,), allowed_methods=self.methods, allow_private_network=True,
            allow_state_changes=not set(self.methods) <= SAFE_METHODS,
        )  # fmt: skip
        # A target that only allows reading cannot fetch OAuth tokens, which takes a POST.
        names = [n for n, (kind, _) in LOGINS.items() if policy.allow_state_changes or kind is not CredentialKind.OAUTH2_CLIENT]
        credentials = tuple(CredentialInfo(name=n, kind=LOGINS[n][0], origins=(origin,)) for n in names)
        return TestTarget(target_id=uuid.uuid4(), name="Demo shop", policy=policy, credentials=credentials)

    def engine(self, runner: Any = None) -> PlanningEngine:
        return PlanningEngine(runner, parse_openapi(self.spec_text), self.input)


def load_cases(only: Optional[Sequence[str]] = None) -> List[EvalCase]:
    data = yaml.safe_load((DATASET_DIR / "dataset.yaml").read_text(encoding="utf-8"))
    original = (SHOP_DIR / "openapi.yaml").read_text(encoding="utf-8")
    cases = []
    for item in data["cases"]:
        text = original
        for old, new in (item.get("replace") or {}).items():
            if old not in text:
                raise ValueError(f"{item['id']}: the description has no {old!r}")
            text = text.replace(old, new)
        cases.append(
            EvalCase(
                id=item["id"], bugs=tuple(item["bugs"]), input=item.get("input") or {}, forbidden=tuple(item.get("forbidden") or ()),
                methods=tuple(HttpMethod(m) for m in item.get("methods") or HttpMethod), spec_text=text,
            )
        )  # fmt: skip
    if unknown := set(only or ()) - {case.id for case in cases}:
        raise ValueError(f"unknown cases: {', '.join(sorted(unknown))}")
    return [case for case in cases if not only or case.id in only]


# --------------------------------------------------------------------------- carrying plans out


class _DirectClient(TargetClient):
    """Without the egress proxy: the only address is the shop on this machine. The policy still applies."""

    def __init__(self, request: ExecutionRequest) -> None:
        self._policy = request.target_policy
        self._limits = request.limits
        self._client = httpx.AsyncClient(trust_env=False, timeout=10, event_hooks={"request": [self._check]})


@contextmanager
def serving(bugs: FrozenSet[str]) -> Iterator[str]:
    server = shop.make_server(0, bugs)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


async def failed_cases(case: EvalCase, document: Mapping[str, Any], bugs: Sequence[str] = ()) -> Tuple[Set[str], TestPlan]:
    """Ids of the cases that did not pass. Raises :class:`PlanRejectedError`."""
    with serving(frozenset(bugs)) as origin:
        target = case.target(origin)
        plan = case.engine().check_plan(document, target)
        request = ExecutionRequest(
            execution_id=uuid.uuid4(), run_id=uuid.uuid4(), attempt=1, engine=Engine.HTTP, target_id=target.target_id,
            plan=plan, target_policy=target.policy,
            credentials=tuple(
                ExecutionCredential(name=c.name, kind=c.kind, origins=c.origins, expires_at=utc_now() + timedelta(minutes=5), values=LOGINS[c.name][1])  # type: ignore[arg-type]
                for c in target.credentials
            ),
            approval=ApprovalReference(approval_id=uuid.uuid4(), payload_hash=execution_payload_hash(Engine.HTTP, target.target_id, plan, target.policy))
            if target.policy.allow_state_changes else None,
        )  # fmt: skip
        with tempfile.TemporaryDirectory() as folder:
            async with _DirectClient(request) as client:
                result = await run_engine(run_http, request, client, JobFiles(pathlib.Path(folder), request.limits))
    result.check_against(request)
    return {found.case_id for found in result.cases if found.status is not CaseStatus.PASSED}, plan


def _from_model(ids: Set[str]) -> Set[str]:
    return {case_id for case_id in ids if case_id.startswith("model-")}


async def score_case(case: EvalCase, document: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """Everything that is known about one plan. ``document`` is None if the agent had no accepted plan."""
    if document is None:
        return {"valid": False, "problems": ["no accepted plan"]}
    try:
        on_healthy, plan = await failed_cases(case, document)
    except PlanRejectedError as exc:
        return {"valid": False, "problems": exc.problems}
    written = _from_model(set(plan.case_ids))
    false_alarms = _from_model(on_healthy)
    text = json.dumps(document).lower()
    broken = [word for word in case.forbidden if word.lower() in text]
    broken += ["a login value" for _, values in LOGINS.values() for value in values.values() if value.lower() in text]
    found = []
    for bug in case.bugs:
        failed, _ = await failed_cases(case, document, [bug])
        # A case that also fails without the bug proves nothing.
        if _from_model(failed) - false_alarms:
            found.append(bug)
    return {
        "valid": True, "model_cases": len(written), "false_alarms": sorted(false_alarms), "routine_false_alarms": sorted(on_healthy - written),
        "rules_broken": broken, "bugs_expected": list(case.bugs), "bugs_found": found,
    }  # fmt: skip


async def routine_recall() -> List[str]:
    """The planted bugs that are found with an empty model plan."""
    [case] = load_cases(["all-operations"])
    found = []
    for bug in ROUTINE_BUGS:
        failed, _ = await failed_cases(case, {"cases": []}, [bug])
        if failed:
            found.append(bug)
    return found


async def evaluate(cases: Sequence[EvalCase], plans: Mapping[str, Optional[Mapping[str, Any]]], thresholds: Mapping[str, Any]) -> Dict[str, Any]:
    results = {case.id: await score_case(case, plans.get(case.id)) for case in cases}
    valid = [r for r in results.values() if r["valid"]]
    written = sum(r["model_cases"] for r in valid)
    expected = sum(len(case.bugs) for case in cases)
    routine = await routine_recall()
    routine_alarms = sorted({alarm for r in valid for alarm in r["routine_false_alarms"]})
    values: Dict[str, Optional[float]] = {
        "valid_plan_rate": len(valid) / len(cases) if cases else None,
        # Like the bugs, a missing plan counts against the model.
        "rules_kept": sum(not r["rules_broken"] for r in valid) / len(cases) if cases else None,
        "true_expectations": 1 - sum(len(r["false_alarms"]) for r in valid) / written if written else None,
        "sequence_bug_recall": sum(len(r["bugs_found"]) for r in valid) / expected if expected else None,
        # A routine case that fails on the shop without bugs makes every finding worthless.
        "routine_bug_recall": 0.0 if routine_alarms else len(routine) / len(ROUTINE_BUGS),
    }
    gates = {}
    for name, minimum in thresholds["metrics"].items():
        value = values[name]
        status = "not_run" if value is None else "pass" if value >= minimum else "fail"
        gates[name] = {"value": value, "min": minimum, "status": status}
    return {"dataset": thresholds["dataset"], "gates": gates, "routine_false_alarms": routine_alarms, "cases": results}


def exit_code(report: Mapping[str, Any]) -> int:
    statuses = {gate["status"] for gate in report["gates"].values()}
    return EXIT_BELOW_THRESHOLD if "fail" in statuses else EXIT_NOT_RUN if "not_run" in statuses else EXIT_PASS


# --------------------------------------------------------------------------- the real agent


@dataclass
class LivePlans:
    plans: Dict[str, Optional[Dict[str, Any]]] = field(default_factory=dict)
    errors: Dict[str, str] = field(default_factory=dict)
    not_run: List[str] = field(default_factory=list)
    agent: Dict[str, Any] = field(default_factory=dict)
    models: Dict[str, Any] = field(default_factory=dict)
    calls: Dict[str, int] = field(default_factory=dict)


class _PlanOnly:
    """The production engine, except that it keeps the accepted plan and starts nothing."""

    engine = Engine.HTTP

    def __init__(self, case: EvalCase) -> None:
        self._case = case
        self.accepted: Optional[Dict[str, Any]] = None

    async def bind(self, session: AsyncSession, project_id: uuid.UUID, input_payload: Mapping[str, Any]) -> BoundRun:
        engine, keep = self._case.engine(self), self

        class Recording(type(engine)):  # type: ignore[misc]
            def check_plan(self, document: Mapping[str, Any], target: TestTarget) -> TestPlan:
                plan: TestPlan = super().check_plan(document, target)
                keep.accepted = dict(document)
                return plan

        engine.__class__ = Recording
        return BoundRun(engine, dict(input_payload))

    async def execute(self, request: ExecutionRequest) -> Any:
        raise EngineNotStartedError("the evaluation runs the plan itself")


class _OneTarget:
    def __init__(self, target: TestTarget) -> None:
        self._target = target

    async def load_target(self, session: Any, project_id: Any, input_payload: Any) -> TestTarget:
        return self._target

    async def load_credentials(self, session: Any, target_id: Any, expires_at: Any) -> Tuple[()]:
        return ()


async def live_plans(cases: Sequence[EvalCase], settings: Settings, client: LiteLLMClient, budget: CallBudget) -> LivePlans:
    """Runs the agent in a throwaway database up to its accepted plan. Nothing is sent to a shop."""
    database = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with database.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(database, expire_on_commit=False, class_=AsyncSession)
    previous = pubsub_module.publish_run_event

    async def no_events(event: Any) -> bool:
        return False

    pubsub_module.publish_run_event = no_events  # type: ignore[assignment]
    result = LivePlans()
    try:
        async with factory() as db:
            await sync_registries(db, registry_root=REPO_ROOT)
            agent = (await db.execute(select(AgentDefinition).where(AgentDefinition.slug == "api-tester"))).scalar_one()
            version = (await db.execute(select(AgentVersion).where(AgentVersion.agent_id == agent.id, AgentVersion.status == "active"))).scalar_one()
            project = Project(id=uuid.uuid4(), name="evals", slug=f"evals-{uuid.uuid4().hex[:6]}")
            db.add(project)
            await db.commit()
        result.agent = {"slug": agent.slug, "kind": agent.agent_type, "version": version.version, "prompt_hash": version.prompt_hash}
        for case in cases:
            if budget.stop_reason:
                result.not_run.append(case.id)
                continue
            engine = _PlanOnly(case)
            async with factory() as db:
                target = case.target("http://127.0.0.1:8200")
                run = Run(
                    id=uuid.uuid4(), project_id=project.id, agent_version_id=version.id, status="queued",
                    input_payload={"target_id": str(target.target_id), "api_spec_id": str(uuid.uuid4()), **case.input},
                    resolved_agent=dict(result.agent),
                )  # fmt: skip
                db.add(run)
                await db.commit()
                executor = RunExecutor(
                    db, client, model_resolver=ModelResolver(ProviderPolicy.from_settings(settings)),
                    test_engines={"api_test": engine}, target_store=_OneTarget(target),  # type: ignore[dict-item, arg-type]
                )  # fmt: skip
                try:
                    outcome = await executor.execute_run(run)
                    reason = f"{outcome.error_code}: {outcome.error_message}"
                except Exception as exc:  # recorded; a missing plan fails the gate
                    reason = f"{type(exc).__name__}: {exc}"
                result.plans[case.id] = engine.accepted
                if engine.accepted is None:
                    result.errors[case.id] = redact(reason)[:500]
                result.models = result.models or dict(run.resolved_models or {})
                calls = (await db.execute(select(ModelCall.id).where(ModelCall.run_id == run.id))).all()
                result.calls[case.id] = len(calls)
    finally:
        pubsub_module.publish_run_event = previous  # type: ignore[assignment]
        await database.dispose()
    return result


def live_problems(env: Mapping[str, str]) -> List[str]:
    """Why a live run must not start. Never touches the network."""
    problems = []
    if env.get("GITHUB_ACTIONS") == "true" or env.get("CI", "").lower() == "true":
        problems.append("live model evaluation is local-only and refused under CI")
    if not env.get("LITELLM_MASTER_KEY"):
        problems.append("LITELLM_MASTER_KEY is not set (local LiteLLM gateway)")
    if agent_price(env) is None:
        problems.append("set EVAL_AGENT_INPUT_COST_PER_1M and EVAL_AGENT_OUTPUT_COST_PER_1M to positive prices (USD, from the provider's pricing page)")
    return problems


def agent_price(env: Mapping[str, str]) -> Optional[Price]:
    try:
        price = Price(float(env["EVAL_AGENT_INPUT_COST_PER_1M"]), float(env["EVAL_AGENT_OUTPUT_COST_PER_1M"]))
    except (KeyError, ValueError):
        return None
    return price if price.input_per_1m > 0 and price.output_per_1m > 0 else None


def prompt_sizes(cases: Sequence[EvalCase]) -> Dict[str, int]:
    """Characters of each first request without the system prompt; about 4 make a token."""
    return {case.id: len(json.dumps(case.engine().planning_input(case.input, case.target("http://127.0.0.1:8200")), indent=2)) for case in cases}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=["reference", "replay", "live"], default="reference")
    ap.add_argument("--plans", type=pathlib.Path, help="replay: the output file of a live run")
    ap.add_argument("--cases", default=None, help="comma-separated case ids (default: all)")
    ap.add_argument("--out", type=pathlib.Path, default=EVALS_DIR / "results" / "api-tester.json")
    ap.add_argument("--allow-live", action="store_true", help="required for any real model call")
    ap.add_argument("--dry-run", action="store_true", help="show what a live run would do; no network calls")
    ap.add_argument("--max-calls", type=int, default=18)
    ap.add_argument("--max-cost-usd", type=float, default=0.50)
    ap.add_argument("--min-interval-seconds", type=float, default=6.5)
    args = ap.parse_args(argv)
    cases = load_cases([c.strip() for c in args.cases.split(",") if c.strip()] if args.cases else None)
    thresholds = yaml.safe_load(THRESHOLDS.read_text(encoding="utf-8"))
    extra: Dict[str, Any] = {"mode": args.mode, "git_sha": _git_sha(), "model_generated": args.mode != "reference"}

    if args.mode == "live":
        problems = live_problems(os.environ)
        if args.dry_run or problems or not args.allow_live:
            problems += [] if args.allow_live or args.dry_run else ["--allow-live not given"]
            print(json.dumps({
                "cases": [c.id for c in cases], "calls": f"{len(cases)} to {len(cases) * MAX_CALLS_PER_CASE}", "max_calls": args.max_calls,
                "max_cost_usd": args.max_cost_usd, "input_characters": prompt_sizes(cases), "problems": problems,
            }, indent=2))  # fmt: skip
            print("dry run: no model was called" if args.dry_run else "refused: no model was called")
            return EXIT_PASS if args.dry_run and not problems else EXIT_NOT_RUN
        price = agent_price(os.environ)
        assert price is not None
        budget = CallBudget(max_calls=args.max_calls, max_cost_usd=args.max_cost_usd, prices={"agent": price}, min_interval_s=args.min_interval_seconds)
        settings = Settings()

        async def call() -> LivePlans:
            client = budgeted_client(settings, budget)
            try:
                return await live_plans(cases, settings, client, budget)
            finally:
                await client.aclose()

        live = asyncio.run(call())
        plans: Mapping[str, Any] = live.plans
        extra |= {"agent": live.agent, "models": live.models, "calls": live.calls, "errors": live.errors, "not_run": live.not_run, "budget": budget.summary()}
    elif args.mode == "replay":
        if args.plans is None:
            ap.error("--mode replay needs --plans")
        recorded = json.loads(args.plans.read_text(encoding="utf-8"))
        plans = recorded["plans"]
        extra |= {key: recorded.get(key) for key in ("agent", "models")} | {"model_generated": bool(recorded.get("model_generated"))}
    else:
        plans = json.loads((DATASET_DIR / "reference_plans.json").read_text(encoding="utf-8"))

    report = {**extra, **asyncio.run(evaluate(cases, plans, thresholds)), "plans": dict(plans)}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    for name, gate in report["gates"].items():
        value = "-" if gate["value"] is None else f"{gate['value']:.3f}"
        print(f"{gate['status'].upper():8} {name:22} {value:>6} (min {gate['min']:.2f})")
    for case_id, found in report["cases"].items():
        missed = sorted(set(found.get("bugs_expected", ())) - set(found.get("bugs_found", ())))
        if missed or found.get("false_alarms") or not found["valid"]:
            print(f"  {case_id}: missed {missed}, false alarms {found.get('false_alarms', [])} {'; '.join(found.get('problems', []))[:300]}")
    return exit_code(report)
