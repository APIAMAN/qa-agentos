"""The only way out of a test runner: a proxy that checks every connection against the job's policy.

Runs in its own container with nothing but this package, ``execution_contracts``, ``pydantic`` and ``h11``.
See docs/adr/ADR-008-egress-proxy.md.
"""
