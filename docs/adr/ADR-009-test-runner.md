# ADR-009: Tests run in a locked-down runner, one process per job

- Status: Accepted
- Date: 2027-01-02
- Depends on: [ADR-006](ADR-006-test-run-graph.md), [ADR-008](ADR-008-egress-proxy.md)

## Context

Generated tests handle credentials and untrusted answers. They must not run in the worker, which has the database and
all keys. A job must also end completely when its run is cancelled or its worker dies.

## Decision

A small service (`qa_agentos/runner`, image `deploy/runner`, Compose service `http-runner`, profile `runners`) runs the
tests. It is only on the `runners` network, so its way out is the egress proxy. It has no platform code or keys.

**Protocol.** The worker (`runtime/testruns/runner_client.py`) sends the `ExecutionRequest` and the egress pass in one
HTTP request with `RUNNER_TOKEN`. The answer is a stream: an empty line every 2 seconds, then the result. The open
connection is the lease. When it closes, for whatever reason, the runner ends the job.

**One process per job.** The service starts a fresh Python process with its own folder in memory and without the
service's environment. At the end it kills the job's process group and anything that left the group, then deletes the
folder. A job ends itself at its time limit and keeps the finished cases; if it does not, it is killed 10 seconds later.

**What a job cannot do.** The container runs as `nobody` with a read-only filesystem, no capabilities and limits on
memory, CPU and processes. Jobs run as the same user as the service, so the service makes its memory and environment
unreadable. For the same reason the container has no `init` process, which would show the token. Each job
process has its own memory limit, and all of them together fit into the container, so a job that needs too much fails
alone. If the container runs out of memory all the same, the kernel ends jobs before the service.

**Started or not.** `EngineNotStartedError` means that the tests have certainly not started: no connection, no free
place, or a refused request. The run is then retried even if the tests change data. After that point, a lost connection
counts as started, and ADR-006 applies: read-only tests run again, data-changing tests end `inconclusive`.

**Engines.** The API test engine comes with M4. Until then the image has only a probe that compares status codes, and it
is off unless `RUNNER_ENABLE_PROBE` is set. Engines use `TargetClient`, which checks the address and method of every
request. The proxy cannot do that for HTTPS.

## Alternatives

- **A container per job** needs the Docker socket, which gives control of the host.
- **A container that exits after each job** is simpler, but Docker waits longer and longer before it restarts one that
  keeps exiting: 14 seconds before the ninth start.
- **A Hatchet worker in the runner** would give the runner a platform token and a way to the platform's network.

## Consequences

- Jobs share a kernel, a user and a container. Separate processes do not protect one job from another as well as
  separate containers would.
- Traffic between worker and runner is not encrypted. It stays on an internal Docker network.
- The worker is on the `runners` network too, so a runner can open connections to it. The worker listens on no port.
- If the runner's computer disappears without closing connections, the worker notices after 15 seconds. If the worker's
  does, the job ends at its time limit at the latest.
- Case results arrive together at the end. There is no live progress yet.
