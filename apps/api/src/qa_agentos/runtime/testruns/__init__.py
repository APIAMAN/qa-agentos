"""Test runs: plan tests, get them approved, run them against a target and report a verdict."""

from qa_agentos.runtime.testruns.engine import (
    ENGINE_BY_KIND,
    BoundRun,
    CredentialInfo,
    CredentialsUnavailableError,
    EngineFailedError,
    EngineInputError,
    EngineNotStartedError,
    ExecutionOutput,
    PlanRejectedError,
    TargetStore,
    TargetUnavailableError,
    TestEngine,
    TestTarget,
)
from qa_agentos.runtime.testruns.graph import TestRunContext, build_test_run_graph
from qa_agentos.runtime.testruns.verdict import TestRunReport, Verdict

__all__ = [
    "ENGINE_BY_KIND",
    "BoundRun",
    "CredentialInfo",
    "CredentialsUnavailableError",
    "EngineFailedError",
    "EngineInputError",
    "EngineNotStartedError",
    "ExecutionOutput",
    "PlanRejectedError",
    "TargetStore",
    "TargetUnavailableError",
    "TestEngine",
    "TestRunContext",
    "TestRunReport",
    "TestTarget",
    "Verdict",
    "build_test_run_graph",
]
