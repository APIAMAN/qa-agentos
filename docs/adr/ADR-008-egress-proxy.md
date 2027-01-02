# ADR-008: Test runners reach targets only through an egress proxy

- Status: Accepted
- Date: 2027-01-02
- Depends on: [ADR-006](ADR-006-test-run-graph.md), [ADR-007](ADR-007-targets-and-credentials.md)

## Context

Generated tests send requests to addresses that come from plans and from the target's own answers. Checking an address
before sending is not enough: a public name can point to a private address, or change between check and use.

## Decision

Runners live on an internal Docker network without a route to the internet. Their only way out is a small proxy
(`qa_agentos/egress`, image `deploy/egress-proxy`, Compose profile `runners`).

**Passes.** For each execution the worker issues a pass: the target policy, the execution id and an expiry (at most
15 minutes), signed with `EGRESS_PROXY_KEY`. The runner shows it as proxy credentials but cannot change it or make one.
The proxy keeps no state and needs no database.

**Checks, for every connection:**

1. The pass is genuine and has not expired. Open connections end when it does.
2. Scheme, host and port are an allowed origin. `CONNECT` counts as `https` only, and plain HTTP is never tunnelled,
   because a tunnel hides the method. Plain HTTP also needs an allowed method.
3. Every IP address of the name is allowed by the policy. One blocked address refuses the name.
4. The connection goes to a checked IP address, so there is no second lookup.

Metadata services are always blocked. Private addresses need the target's setting and the server's
`ALLOW_PRIVATE_TARGETS`. Plain HTTP is parsed and written anew with the checked `Host`, one request per connection.

Refusals have a code in `X-Egress-Code` and in the reason phrase, so a runner can report `policy_block` instead of a
failed test. Logs contain the execution id, host, port and code, never paths, headers or passes.

**Deployment.** The proxy runs as `nobody` with a read-only filesystem, no capabilities and limits on memory, CPU and
processes. It is not on the default network. Postgres, Redis, MinIO, Hatchet and LiteLLM are now published on
`127.0.0.1` only; otherwise a private target could reach them through the host's address.

## Alternatives

- **Smokescreen** is proven, but its rules belong to fixed roles. Rules per execution need custom Go code.
- **Squid or Envoy** would need an external service for rules per execution.

## Consequences

- The proxy is security code that we maintain. It is kept small, and `apps/api/tests_containers` tests the real image
  and networks in CI.
- For HTTPS the proxy does not see the method or path, so the runner must enforce the methods. A server that hosts
  several sites could also be asked for another of them inside the tunnel.
- WebSockets to plain `http` targets are refused.
- With `ALLOW_PRIVATE_TARGETS`, a target may be any private address the proxy can reach, including other machines on the
  local network.
