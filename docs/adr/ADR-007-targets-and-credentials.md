# ADR-007: Test targets and encrypted credentials

- Status: Accepted
- Date: 2027-01-02
- Depends on: [ADR-006](ADR-006-test-run-graph.md)

## Decision

**Targets.** A test run names a `target_id` in its input. The target (`test_targets`) says which addresses and
methods the tests may use, their limits, and whether they may change data. The rules are those of `TargetPolicy` and
`ExecutionLimits` in the execution contracts. Targets are disabled, never deleted, because old runs refer to them.
Private addresses need both the target's `allow_private_network` and the server's `ALLOW_PRIVATE_TARGETS`, which is
off by default and is checked again when a run starts. Cloud metadata addresses are always refused.

**Credentials.** `target_credentials` stores login data encrypted with Fernet, using `TARGET_CREDENTIALS_KEY`.

- There is no default key. Without one, saving fails with 503 and runs that need a credential fail.
- The encrypted text contains the ids of its credential and target, so a value copied to another row is refused.
- The API never returns values. They can be replaced or deleted; name, kind and addresses are fixed.
- A credential can only be sent to addresses of its own target.
- Validation errors on these routes leave out the rejected input, because it may be a password.

**Scopes.** `targets:read`, `targets:write` and `credentials:write`. Signed-in users have every scope.

**Runs.** A target store shared by all engines loads the target when the run starts, at the approval gate and again
right before the tests. A changed policy needs a new approval or ends the run. The worker decrypts the credentials
after the last check and before the execution is recorded, so a bad key stops the run before anything happened in the
target. The values exist only in the `ExecutionRequest` given to the engine, and expire with the job.

The values are removed from the runner's messages before the result is saved. A secret inside an identifier, such as a
file name, makes the result invalid. If an engine crashes, only the type of its error is kept.

## Changing the key

1. Put the new key first: `TARGET_CREDENTIALS_KEY=new,old`. Restart the API and the workers.
2. Run `python -m qa_agentos.modules.targets.rotate`.
3. Remove the old key and restart again.

## Limits

- Losing the key loses the credentials. Back it up separately from the database.
- The API and the worker both hold the key, so either can decrypt every credential.
- An approval covers the plan, target and policy, not the credential's value. Replacing a password needs no approval.
- Cleaning finds a value as it is and in common encodings (URL, HTML, JSON, base64), not one that the target cut or
  encoded in another way. Artifacts are not cleaned.
- A public name that points to a private address can only be stopped by whoever connects (the runner's proxy).
