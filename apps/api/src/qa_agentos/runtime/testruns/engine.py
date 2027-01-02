"""What the test-run graph needs from a test engine (HTTP or browser).

The graph owns planning, approval, recovery and the verdict. An engine knows its plan format and how
to run it. Engines are passed to the executor by agent kind.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, ClassVar, Dict, List, Mapping, Protocol, Sequence

from pydantic import BaseModel, ConfigDict, Field

from qa_agentos.core.agent_kinds import API_TEST, BROWSER_TEST
from qa_agentos.execution_contracts import (
    Engine,
    ExecutionLimits,
    ExecutionRequest,
    ExecutionResult,
    TargetPolicy,
    TestPlan,
)

ENGINE_BY_KIND: Mapping[str, Engine] = {API_TEST: Engine.HTTP, BROWSER_TEST: Engine.BROWSER}


class TestTarget(BaseModel):
    """The system under test, with the limits that apply to this run."""

    __test__ = False  # not a pytest class

    model_config = ConfigDict(extra="forbid", frozen=True)

    target_id: uuid.UUID
    name: Annotated[str, Field(min_length=1, max_length=200)]
    policy: TargetPolicy
    limits: ExecutionLimits = ExecutionLimits()


class TargetUnavailableError(Exception):
    """The run's target does not exist, is disabled or may not be used. The message is shown to users."""


class PlanRejectedError(Exception):
    """The plan breaks a rule of the engine or the target. The problems are sent to the model for repair."""

    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems: List[str] = list(problems)


class TestEngine(Protocol):
    __test__: ClassVar[bool] = False

    @property
    def engine(self) -> Engine: ...

    @property
    def plan_schema(self) -> Dict[str, Any]:
        """JSON Schema of the plan document that the model writes."""

    async def load_target(self, project_id: uuid.UUID, input_payload: Mapping[str, Any]) -> TestTarget:
        """The target as it is configured now. Called again right before the tests may run.

        Raises :class:`TargetUnavailableError`.
        """

    def check_plan(self, document: Mapping[str, Any], target: TestTarget) -> TestPlan:
        """Turn a plan document into the exact plan to run. Must be deterministic and must refuse
        everything ``target.policy`` forbids. Raises :class:`PlanRejectedError`."""

    def describe_case(self, plan: TestPlan, case_id: str) -> str:
        """One line for the person who approves, built from the fields that will be executed. It must name
        every request or action that may change data."""

    async def execute(self, request: ExecutionRequest) -> ExecutionResult:
        """Run the plan. Must stop the real work when it is cancelled."""
