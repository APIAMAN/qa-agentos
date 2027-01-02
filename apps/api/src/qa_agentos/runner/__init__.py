"""Runs test executions in a locked-down container, one fresh process per job.

Contains no platform code or keys: it gets each job with its credentials and egress pass over HTTP, and
can reach targets only through the egress proxy. See docs/adr/ADR-009-test-runner.md.
"""
