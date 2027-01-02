# ADR-006: Test-run graph, approval gate and worker pools

## Status
Accepted

## Context
M4 (API tests) and M5 (browser tests) run generated tests against real systems. The generic graph does
not fit: a model that controls a tool loop could start tests nobody approved, and a retry could repeat
tests that change data.

## Decision
**One fixed graph for both kinds of test agent** (`runtime/testruns/`):

```
prepare -> plan (model) -> check_plan -> approval_gate -> execute -> verdict -> finish
```

- **The agent's `kind` picks the graph and the worker pool.** `generic_react` keeps the generic graph;
  `api_test` and `browser_test` use this one. The kind is saved with the run, so a registry change does
  not affect existing runs. An unknown kind fails the run (`UNKNOWN_AGENT_KIND`) and is refused by the
  registry loader.
- **Only `plan` calls a model.** Checking the plan, the approval text and the verdict are code. A run
  whose input has a `saved_plan` skips `plan` and needs no model; the plan gets the same checks.
- **Engines are injected** (`TestEngine`): target, plan schema, plan check, a one-line description per
  case, and execution, using the versioned execution contracts. No engine exists yet, so test agents
  fail with `TEST_ENGINE_UNAVAILABLE`.
- **Approval gate.** If the target policy allows state changes, a person must approve the exact plan,
  target and policy, identified by `execution_payload_hash`. The gate uses LangGraph's `interrupt()` and
  runs again from the top after each pause. It then loads the target again and checks the plan against
  it, so a changed target needs a new approval. Approvals created through the API never open the gate.
- **Execution is recorded before it starts** (`run_steps`, type `test_execution`), and checkpoints are
  written synchronously. After a crash, read-only tests start again. Tests that may change data are
  never started twice: the run ends with the verdict `inconclusive`.
- **The run guard** (`runtime/guard.py`) writes the heartbeat and checks the run every
  `RUN_CHECK_INTERVAL_SECONDS` during a test job or a model call, for every kind of agent. It stops the
  work if the run was cancelled or taken over. It does not depend on Hatchet's cancel signal.

A run **succeeds** when the tests were carried out, whatever they found. The verdict (`passed`, `failed`
or `inconclusive`) is in the output (`TestRunReport`). `passed` needs every planned case to have passed.

**Results are also stored in tables** (`test_executions`, `test_case_results`, migration `0009`), one execution per
start of the tests, in the same transaction as the run step. Recovery uses only the run step. Planned cases are
`pending` until an outcome is reported. A crashed or cancelled execution never reports one, so its row stays `running`
and readers show it as `interrupted`. `GET /v1/runs/{id}/test-results` (`runs:read`) returns every execution and the
cases of the latest one. Run reports have a `tests` section since schema `1.2`. If the run succeeded, the headline
verdict (`run.verdict`) is what the tests found; `run.status` still says how the run ended.

## Consequences
- **Pros:** nothing runs unapproved or twice without a decision in code; both engines share recovery,
  cancellation and approval; the graph is tested with a fake engine.
- **Cons:** a crash during tests that change data costs the result, even if the tests had finished.
- Requesting another approval through the API while tests run, and approving it before they end, hands
  the run to a new attempt. That stops the tests; if they may change data, the verdict is `inconclusive`.
- Anyone with approval rights can approve their own run, as before. Requiring a second person is a
  separate decision.
- A waiting run has no time limit.
- Engines must stop the real work when they are cancelled, must not put secrets in error messages or
  results, and must name every data-changing action in `describe_case`.
