# ADR-010: Code writes the routine API tests and decides; the model only adds cases

- Status: Accepted
- Date: 2027-01-02
- Depends on: [ADR-006](ADR-006-test-run-graph.md), [ADR-007](ADR-007-targets-and-credentials.md), [ADR-009](ADR-009-test-runner.md)

## Context

M4 tests an HTTP API against its OpenAPI description. A model is good at understanding what an API is for, and bad at
writing fifty similar requests without a mistake. It must also never decide whether a test passed, choose an address or
see a password. Results have to be repeatable, or a saved suite is worth nothing.

## Decision

**Descriptions are versions.** `modules/api_specs` reads OpenAPI 3.0 and 3.1, as JSON or YAML, and turns both into one
form. A stored description never changes; other content under the same name becomes the next version. The reader follows
no link out of the document, so an upload cannot make the server request anything. Errors come with their place.

**Code writes the routine cases** (`modules/api_tests/routine.py`): a valid request, missing and wrong values, values at
and beyond the limits, and requests without a login or with a made-up one. The same description and target always give
the same cases.

**The model adds up to 20 cases** of up to 8 steps. It names operations, values, expected status codes and checks, in a
fixed schema. Code builds the requests. A plan that breaks a rule goes back to the model with the reasons, at most twice.
The rules include: only operations, methods and logins that exist and are allowed, no login headers of its own, and a
successful deletion only of something the same case created.

**The plan is complete.** `HttpPlan` (`runner/http_plan.py`) holds every request, expectation and schema, and the names
of credentials, but never their values. The approval covers its hash. The runner needs nothing else, and a saved suite is
that plan, unchanged. A rerun uses no model; only the address and the choice of credentials can differ, and the plan is
checked against the target again.

**The runner decides** (`runner/http_engine.py`). Requests run one after another. A case ends at its first step that goes
wrong. An answer with the wrong status, or one that does not match the description, is a failure. A target that cannot be
reached, or that limits requests, is an error and not a failure. Only requests that change nothing are sent again after a
lost connection. Each case that does not pass leaves one file with its requests and answers.

**Secrets are removed twice.** The runner removes the run's credentials and every token it fetched, and hides headers and
fields with names such as `password`. The worker then removes the credentials again. Only the runner knows fetched tokens.

## Alternatives

- **The model writes test code.** It would need a sandbox for arbitrary code, and nobody could approve it at a glance.
- **Schemathesis** finds more unusual values, but its cases differ from run to run, and it has its own way of sending
  requests, past our checks. It can be added later as another source of cases.
- **The model writes everything** costs more and misses routine cases at random.
- **The model judges the answers.** The same answer could then pass today and fail tomorrow.

## Consequences

- A bug is only found if the description or a case says what is right. An incomplete description gives weak tests.
- Regular expressions from a description run in Python and can take for ever on the right text. They run in the job's
  process, which is killed at its time limit, so they cost that run and no other.
- Data that the tests create stays there unless a case deletes it. Use a test environment.
- Response bodies of failed cases are stored. They are marked as sensitive, because they can hold customer data.
- The probe of ADR-009 stays for tests of the runner. It takes the place of the API test engine while it is on.
