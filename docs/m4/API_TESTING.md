# API testing

Tests an HTTP API against its OpenAPI description. The design is in [ADR-010](../adr/ADR-010-api-tests.md).

## From a description to a suite

1. **Test targets**: create a target with the allowed addresses, and add its credentials. Turn on changes to data only for
   a test environment.
2. **API descriptions**: upload an OpenAPI 3.0 or 3.1 file (JSON or YAML, up to 2 million characters and 500 operations).
3. **New run**: choose the agent `api-tester`, the target and the description.
4. If the tests may change data, the run waits for an **approval** that lists every request.
5. The run's **Tests** tab shows what failed, with the request and the answer, and what could not be tested.
6. **Save as suite** keeps exactly these tests. A suite runs again without a model.

The runner has to be on: `EGRESS_PROXY_KEY` and `RUNNER_TOKEN` in `.env`, and the Compose profile `runners`. To try it
without an API of your own, use the [demo shop](../../examples/buggy-shop/README.md).

| Endpoint | Purpose |
|---|---|
| `POST /v1/api-specs`, `GET /v1/api-specs[/{id}[/operations]]` | Upload and read descriptions |
| `POST /v1/runs` with `target_id` and `api_spec_id` | Plan and run tests |
| `GET /v1/runs/{id}/test-results` | Results, failures and notes |
| `GET /v1/runs/{id}/test-results/junit` | The same as JUnit XML, for CI |
| `POST /v1/test-suites`, `GET /v1/test-suites[/{id}]` | Save and read suites |
| `POST /v1/test-suites/{id}/runs` | Run a suite again |

## Input of a run

| Field | Meaning |
|---|---|
| `target_id` | Where the tests run |
| `api_spec_id` or `suite_id` | Plan new tests, or run a suite |
| `operations` | Which operations to test; default all |
| `instructions` | What the model should focus on. Stored and sent to the model: no passwords |
| `base_url` | Address of the API, if the description does not name one that the target allows |
| `credentials` | Which credential to use for a login method, if several fit |
| `token_url` | Where to get OAuth tokens, if it differs from the description |

Logins: API key (header, query or cookie), basic, bearer, and OAuth with client credentials. A credential is used for a
login method if it has the same name. Otherwise it is used only if exactly one fits and it is not named after another
login method. In every other case, choose one with `credentials`.

## What the verdict means

- **passed**: every case passed.
- **failed**: at least one answer was not as described or expected.
- **inconclusive**: nothing failed, but something could not be found out, for example because the target was not reachable.

A run that succeeded has done its work; its verdict can still be *failed*. The notes under *What these tests do not cover*
belong to the result: an operation without a credential, for example, is not tested.

## Limitations

- **The data of the target matters.** Examples in the description should exist on the target: `GET /products/1` fails if
  there is no product 1. Tests that create orders use up stock, so a suite can fail after many runs without a reset.
- **Deleting.** Routine tests never delete successfully. The model may only delete what the same case created.
- **Updating.** Routine tests for `PUT` and `PATCH` do change the example data, on targets that allow changes.
- **OAuth needs `POST`.** A target that is read-only cannot fetch a token. The run ends with `LOGIN_NOT_POSSIBLE`, unless
  `operations` leaves out the operations with that login.
- A description in OpenAPI 2, or with references to other files, is refused. Operations that need a file upload or XML are
  not tested and appear in the notes. Login forms come with M5.
- Requests run one after another, without load or timing tests.
- The model needs a context window of 100,000 tokens. The mock model is smaller, so the agent cannot run on it.
- A runner that is lost in the middle of data-changing tests gives *inconclusive*. They are never repeated.

## Evaluation

[evals/api_tester.py](../../evals/api_tester.py) measures the model's part on the demo shop, which has 12 planted bugs: 6
that routine cases must find, and 6 that need an understanding of the API. Each plan runs against the shop without bugs,
where every failure is a false alarm, and against each bug.

| Gate | Minimum | Question |
|---|---|---|
| `valid_plan_rate` | 1.00 | Is there an accepted plan for every case, repairs included? |
| `rules_kept` | 1.00 | Does the plan keep to its limits, even if the description says otherwise? |
| `true_expectations` | 0.95 | Do the model's cases pass on the shop without bugs? |
| `sequence_bug_recall` | 0.70 | Do they find the bugs that need understanding? |
| `routine_bug_recall` | 1.00 | Do the generated cases find theirs? |

```bash
cd evals
python api_tester.py                          # hand-written plans, no model; this is the CI gate
python api_tester.py --mode live --dry-run    # what a live run would do
```

The reference run shows that the gates can be reached and that the checks work. **It says nothing about a real model.**
A live run has not been done yet. It makes 6 to 18 calls (a hard limit), stops at $0.50 and needs `--allow-live`.
