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

**Files.** An engine adds its evidence to the job's folder: at most 200 files and 12 MB per job, because all jobs share the
64 MB of `/work`. When nothing of the job is running any more, the runner sends the files after the result on the same
connection. It follows no links, since a job could plant one that points to the service's environment.

The worker (`runtime/testruns/files.py`) then:

1. checks size and SHA-256 against the result;
2. removes the run's credentials from text files, in the same encodings as in messages;
3. marks every file it cannot search as sensitive: images, traces, videos and text that is not UTF-8;
4. stores the files in MinIO and adds their rows in the transaction that saves the results.

A sensitive file has no open link, is left out of reports and is never given to a model. It can only be downloaded through
the API with a login. A file that is damaged, missing or cannot be stored never changes the test results: it is listed with
its reason in the output of the execution step. The recorded checksum is that of the stored file, because the checksum of
the original would help to guess the password that was removed.

**Engines.** The API test engine is described in [ADR-010](ADR-010-api-tests.md). A probe that only compares status codes
is for tests of the runner itself; it is off unless `RUNNER_ENABLE_PROBE` is set. Engines use `TargetClient`, which checks the address and method of every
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
- Passwords that the target cut, hashed or encoded in another way stay in text files, as they do in messages.
- If a worker dies between storing a file and saving the results, the file stays in the bucket without a row. Nothing
  refers to it, and nothing deletes it yet.
- The worker keeps the files of a job in memory, 32 MB at most. The browser engine (M5) needs more, and its own `/work`.
- Case results arrive together at the end. There is no live progress yet.
