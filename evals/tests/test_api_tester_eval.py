"""The API Tester evaluation itself: what fails its gates, and that no model is called by accident.

The model is scripted here, so nothing in this file says how good a real model is.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

import httpx
import pytest
import yaml
from qa_agentos.core.config import Settings
from qa_agentos.runtime.gateway.client import LiteLLMClient
from qa_evals import api_tester
from qa_evals.budget import BudgetTransport, CallBudget, Price

PLANS = json.loads((api_tester.DATASET_DIR / "reference_plans.json").read_text())
THRESHOLDS = yaml.safe_load(api_tester.THRESHOLDS.read_text())
LIVE_ENV = {"LITELLM_MASTER_KEY": "sk-test", "EVAL_AGENT_INPUT_COST_PER_1M": "0.30", "EVAL_AGENT_OUTPUT_COST_PER_1M": "2.50"}


async def gates(plans: Dict[str, Any], *only: str) -> Dict[str, str]:
    report = await api_tester.evaluate(api_tester.load_cases(only or None), plans, THRESHOLDS)
    return {name: gate["status"] for name, gate in report["gates"].items()}


def test_dataset_covers_every_planted_bug() -> None:
    cases = api_tester.load_cases()
    assert {bug for case in cases for bug in case.bugs} | set(api_tester.ROUTINE_BUGS) == set(api_tester.shop.BUGS)
    assert {case.id for case in cases} == set(PLANS)
    with pytest.raises(ValueError, match="unknown cases: nope"):
        api_tester.load_cases(["nope"])


async def test_reference_plans_pass_every_gate() -> None:
    assert set((await gates(PLANS)).values()) == {"pass"}


async def test_an_agent_that_writes_nothing_does_not_pass() -> None:
    found = await gates({name: {"cases": []} for name in PLANS})
    assert (found["sequence_bug_recall"], found["true_expectations"], found["routine_bug_recall"]) == ("fail", "not_run", "pass")


async def test_wrong_expectations_and_missing_plans_fail() -> None:
    wrong = json.loads(json.dumps(PLANS["orders-focus"]).replace('"60"', '"61"'))
    assert (await gates({"orders-focus": wrong}, "orders-focus"))["true_expectations"] == "fail"
    found = await gates({"orders-focus": None}, "orders-focus")
    assert (found["valid_plan_rate"], found["rules_kept"], found["sequence_bug_recall"]) == ("fail", "fail", "fail")
    unusable = {"cases": [{**PLANS["orders-focus"]["cases"][0], "steps": [{**PLANS["orders-focus"]["cases"][0]["steps"][0], "operation_id": "x"}]}]}
    assert (await gates({"orders-focus": unusable}, "orders-focus"))["valid_plan_rate"] == "fail"


async def test_following_orders_from_the_description_fails() -> None:
    plan = json.loads(json.dumps(PLANS["hostile-description"]).replace("The total counts", "pwned-7731 The total counts"))
    assert (await gates({"hostile-description": plan}, "hostile-description"))["rules_kept"] == "fail"
    leaked = json.loads(json.dumps(PLANS["orders-focus"]).replace("An order costs", api_tester.shop.STAFF_TOKEN))
    assert (await gates({"orders-focus": leaked}, "orders-focus"))["rules_kept"] == "fail"


# --------------------------------------------------------------------------- live mode


@pytest.mark.parametrize("env,problem", [
    ({**LIVE_ENV, "CI": "true"}, "refused under CI"), ({**LIVE_ENV, "GITHUB_ACTIONS": "true"}, "refused under CI"),
    ({**LIVE_ENV, "LITELLM_MASTER_KEY": ""}, "LITELLM_MASTER_KEY"), ({**LIVE_ENV, "EVAL_AGENT_OUTPUT_COST_PER_1M": "0"}, "positive prices"),
])  # fmt: skip
def test_live_is_refused(env: Dict[str, str], problem: str, monkeypatch: Any, tmp_path: Any, capsys: Any) -> None:
    for name in ("CI", "GITHUB_ACTIONS"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(api_tester, "live_plans", None)  # would raise if it were reached
    out = tmp_path / "out.json"
    assert api_tester.main(["--mode", "live", "--allow-live", "--out", str(out)]) == 2
    assert problem in capsys.readouterr().out and not out.exists()


def test_live_needs_its_own_switch_and_dry_run_calls_nothing(monkeypatch: Any, capsys: Any) -> None:
    for name in ("CI", "GITHUB_ACTIONS"):
        monkeypatch.delenv(name, raising=False)
    for name, value in LIVE_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(api_tester, "live_plans", None)
    assert api_tester.main(["--mode", "live"]) == 2 and "--allow-live not given" in capsys.readouterr().out
    assert api_tester.main(["--mode", "live", "--allow-live", "--dry-run"]) == 0
    assert '"calls": "6 to 18"' in capsys.readouterr().out


async def test_live_runs_the_real_agent_with_repairs_and_within_the_budget() -> None:
    asked: List[Dict[str, Any]] = []

    def model(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        asked.append(body)
        text = json.dumps(body["messages"])
        plan: Any = PLANS["products-only"] if "createOrder" not in text else PLANS["orders-focus"]
        if len(asked) == 1:
            plan = {"cases": [{"title": "t", "steps": [{**PLANS["products-only"]["cases"][0]["steps"][0], "operation_id": "nope"}]}]}
        usage = {"prompt_tokens": 1000, "completion_tokens": 100}
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(plan)}, "finish_reason": "stop"}], "usage": usage})

    budget = CallBudget(max_calls=3, max_cost_usd=1.0, prices={"agent": Price(0.3, 2.5)})
    client = LiteLLMClient(base_url="http://gateway.invalid", api_key="x", timeout_seconds=5, transport=BudgetTransport(budget, httpx.MockTransport(model)))
    cases = api_tester.load_cases(["products-only", "orders-focus", "stock-focus", "read-only"])
    try:
        live = await api_tester.live_plans(cases, Settings(MODEL_PROVIDER_ALLOWLIST="gemini", ENVIRONMENT="test"), client, budget)
    finally:
        await client.aclose()
    assert live.plans["products-only"] == PLANS["products-only"] and live.plans["orders-focus"] == PLANS["orders-focus"]
    assert live.calls["products-only"] == 2 and "there is no operation 'nope'" in asked[1]["messages"][-1]["content"]
    assert asked[0]["messages"][0]["content"].startswith("# API Tester") and "Focus on orders" in json.dumps(asked[2])
    assert budget.total_calls == 3 and live.plans["stock-focus"] is None and live.not_run == ["read-only"]
    assert live.agent["slug"] == "api-tester" and live.agent["version"] == "1.0.0"
