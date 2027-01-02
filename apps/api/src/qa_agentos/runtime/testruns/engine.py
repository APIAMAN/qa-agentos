"""What the test-run graph needs from a test engine (HTTP or browser).

The graph owns planning, approval, recovery and the verdict. An engine knows its plan format and how
to run it. Engines are passed to the executor by agent kind, and share one target store.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Any, ClassVar, Dict, List, Mapping, Protocol, Sequence, Tuple

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from qa_agentos.core.agent_kinds import API_TEST, BROWSER_TEST
from qa_agentos.execution_contracts import (
    CredentialKind,
    Engine,
    ExecutionCredential,
    ExecutionLimits,
    ExecutionRequest,
    ExecutionResult,
    TargetPolicy,
    TestPlan,
)

ENGINE_BY_KIND: Mapping[str, Engine] = {API_TEST: Engine.HTTP, BROWSER_TEST: Engine.BROWSER}


class CredentialInfo(BaseModel):
    """What may be known about a credential outside the runner. Never its values."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    kind: CredentialKind
    origins: Tuple[str, ...]


@dataclass(frozen=True)
class ExecutionOutput:
    """What came back from an engine. Nothing in it has been checked or cleaned yet."""

    result: ExecutionResult
    #: Content of the files in ``result.artifacts``, by name. Files may be missing.
    files: Mapping[str, bytes] = field(default_factory=dict)


class TestTarget(BaseModel):
    """The system under test, with the limits that apply to this run."""

    __test__ = False  # not a pytest class

    model_config = ConfigDict(extra="forbid", frozen=True)

    target_id: uuid.UUID
    name: Annotated[str, Field(min_length=1, max_length=200)]
    policy: TargetPolicy
    limits: ExecutionLimits = ExecutionLimits()
    #: The credentials a plan may refer to by name.
    credentials: Tuple[CredentialInfo, ...] = ()


class TargetUnavailableError(Exception):
    """The run's target does not exist, is disabled or may not be used. The message is shown to users."""


class CredentialsUnavailableError(Exception):
    """A credential of the target cannot be decrypted. The message is shown to users."""


class EngineFailedError(Exception):
    """An engine crashed. Carries only the error's type: its text may contain a credential."""


class EngineNotStartedError(Exception):
    """Raise it from ``execute`` only if the tests have certainly not started: they may then be tried
    again even if they change data. The message must be safe to log."""


class PlanRejectedError(Exception):
    """The plan breaks a rule of the engine or the target. The problems are sent to the model for repair."""

    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems: List[str] = list(problems)


class EngineInputError(Exception):
    """The run's input does not lead to a plan, and the model cannot fix that. The message is shown to users."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class BoundRun:
    """An engine with everything that the input of one run refers to."""

    engine: TestEngine
    #: What the graph works with. A saved plan is under ``SAVED_PLAN_INPUT``.
    input_payload: Mapping[str, Any]


class TestEngine(Protocol):
    __test__: ClassVar[bool] = False

    @property
    def engine(self) -> Engine: ...

    async def bind(self, session: AsyncSession, project_id: uuid.UUID, input_payload: Mapping[str, Any]) -> BoundRun:
        """Load what the input refers to. Everything below is called on the engine this returns.

        Must give the same for every attempt of a run. Raises :class:`EngineInputError`.
        """

    def planning_input(self, input_payload: Mapping[str, Any], target: TestTarget) -> Mapping[str, Any]:
        """What the model is told to plan from. Never credential values. Raises :class:`EngineInputError`."""

    @property
    def plan_schema(self) -> Dict[str, Any]:
        """JSON Schema of the plan document that the model writes."""

    def check_plan(self, document: Mapping[str, Any], target: TestTarget) -> TestPlan:
        """Turn a plan document into the exact plan to run. Must be deterministic and must refuse
        everything ``target.policy`` forbids, and credentials the target does not have. Raises :class:`PlanRejectedError`."""

    def describe_case(self, plan: TestPlan, case_id: str) -> str:
        """One line for the person who approves, built from the fields that will be executed. It must name
        every request or action that may change data."""

    async def execute(self, request: ExecutionRequest) -> ExecutionOutput:
        """Run the plan. Must stop the real work when it is cancelled.

        ``request.credentials`` holds real passwords: never log or store them.
        """


class TargetStore(Protocol):
    async def load_target(
        self, session: AsyncSession, project_id: uuid.UUID, input_payload: Mapping[str, Any]
    ) -> TestTarget:
        """The target as it is configured now. Called again right before the tests may run.

        Raises :class:`TargetUnavailableError`.
        """

    async def load_credentials(
        self, session: AsyncSession, target_id: uuid.UUID, expires_at: datetime
    ) -> Tuple[ExecutionCredential, ...]:
        """The decrypted credentials. Raises :class:`CredentialsUnavailableError`."""
