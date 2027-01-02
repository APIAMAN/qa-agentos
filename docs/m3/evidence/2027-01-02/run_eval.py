"""Launcher for evals/run.py: loads .env, sets the documented variables, controls provider errors.

No scoring, prompt, dataset or threshold is changed. Added behaviour (owner-approved 2026-12-28):
an HTTP 503 is retried at most five times, after 30 s, 1, 2, 4 and 8 min; each attempt counts in the
call budget and is logged and listed under budget.retries_503. A sixth 503 in a row, any other HTTP error, a timeout
or a dropped connection stops the run.
"""
import asyncio, datetime, os, pathlib, sys, time

REPO = pathlib.Path(__file__).resolve().parents[4]
os.chdir(REPO)
for line in (REPO / ".env").read_text(encoding="utf-8").splitlines():
    key, sep, value = line.strip().partition("=")
    if sep and key == "LITELLM_MASTER_KEY":
        os.environ[key] = value.strip().strip("\"'")
os.environ.update(
    LITELLM_ENDPOINT="http://127.0.0.1:4000", MODEL_PROVIDER_ALLOWLIST="gemini", EMBEDDINGS_ENABLED="false",
    EVAL_JUDGE_MODEL_KEY="judge",
    EVAL_AGENT_INPUT_COST_PER_1M="0.30", EVAL_AGENT_OUTPUT_COST_PER_1M="2.50",
    EVAL_JUDGE_INPUT_COST_PER_1M="0.30", EVAL_JUDGE_OUTPUT_COST_PER_1M="2.50",
)
sys.path.insert(0, str(REPO / "evals"))
from qa_evals import budget as b, runner  # noqa: E402

from qa_evals import judge as j  # noqa: E402
import httpx  # noqa: E402

RETRY_WAITS_S = (30, 60, 120, 240, 480)
MAX_RETRIES = len(RETRY_WAITS_S)
after_call, handle, summary, generate = (
    b.CallBudget.after_call, b.BudgetTransport.handle_async_request, b.CallBudget.summary, j.GatewayJudge.generate)


def controlled_after_call(self, role, status_code, body):
    after_call(self, role, status_code, body)
    self.row_503 = getattr(self, "row_503", 0) + 1 if status_code == 503 else 0
    if status_code == 503 and self.row_503 <= MAX_RETRIES:
        entry = {"at": datetime.datetime.now().isoformat(timespec="seconds"), "role": role, "retry": self.row_503}
        self.retries_503 = getattr(self, "retries_503", []) + [entry]
        print(f"RETRY_503 {entry}", file=sys.stderr, flush=True)
    elif status_code >= 400 and not self.stop_reason:
        self.stop_reason = f"provider error ({role}, HTTP {status_code})"


async def controlled_handle(self, request):
    while True:
        try:
            response = await handle(self, request)
        except b.BudgetExceeded:
            raise
        except Exception as exc:
            self.budget.stop_reason = self.budget.stop_reason or f"request failed ({type(exc).__name__})"
            raise
        if response.status_code != 503 or self.budget.stop_reason:
            return response
        await asyncio.sleep(RETRY_WAITS_S[self.budget.row_503 - 1])


def controlled_generate(self, prompt, schema=None, **kw):
    while True:
        try:
            return generate(self, prompt, schema, **kw)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 503 or self.budget.stop_reason:
                raise
        except b.BudgetExceeded:
            raise
        except httpx.TransportError as exc:
            self.budget.stop_reason = self.budget.stop_reason or f"request failed ({type(exc).__name__})"
            raise
        time.sleep(RETRY_WAITS_S[self.budget.row_503 - 1])


b.CallBudget.after_call, b.BudgetTransport.handle_async_request = controlled_after_call, controlled_handle
b.CallBudget.summary = lambda self: {**summary(self), "retries_503": getattr(self, "retries_503", [])}
j.GatewayJudge.generate = controlled_generate
if __name__ == "__main__":
    sys.exit(runner.main())
