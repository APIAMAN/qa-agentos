"""Messages between the worker, the runner service and its job processes.

The worker sends ``POST /v1/executions`` with an ``ExecutionRequest``. The answer is a stream of lines:
empty lines show that the runner is alive, and the last line is the outcome, followed by the job's files. Closing the connection
stops the job.
"""

from __future__ import annotations

import json
from enum import StrEnum
from typing import Annotated, Optional, Self, Tuple

from pydantic import Field, SecretStr, model_validator

from qa_agentos.execution_contracts.base import StrictModel

EXECUTIONS_PATH = "/v1/executions"
HEALTH_PATH = "/health"
PASS_HEADER = "x-egress-pass"
MIN_TOKEN_LENGTH = 32
#: For sending the files of a job, once its result is known.
FILES_SECONDS = 20.0


class RunnerErrorCode(StrEnum):
    # The job was refused before it started.
    UNAUTHORIZED = "UNAUTHORIZED"
    REQUEST_INVALID = "REQUEST_INVALID"
    ENGINE_NOT_AVAILABLE = "ENGINE_NOT_AVAILABLE"
    ALREADY_RUNNING = "ALREADY_RUNNING"
    BUSY = "BUSY"
    # The job started and ended without a result.
    JOB_CRASHED = "JOB_CRASHED"
    JOB_TIMED_OUT = "JOB_TIMED_OUT"


class SentFile(StrictModel):
    name: str
    size: Annotated[int, Field(ge=0)]


class Outcome(StrictModel):
    """Last line of the answer: the JSON of an ``ExecutionResult``, or why there is none.

    The content of ``files`` follows the line, one after the other and without separators.
    """

    result: Optional[str] = None
    error: Optional[RunnerErrorCode] = None
    files: Tuple[SentFile, ...] = ()

    @model_validator(mode="after")
    def _one_of_them(self) -> Self:
        if (self.result is None) == (self.error is None):
            raise ValueError("an outcome is either a result or an error")
        return self


class JobInput(StrictModel):
    """What a job process reads from its standard input. ``request`` contains credentials."""

    request: SecretStr
    egress_pass: SecretStr
    proxy_url: str

    def to_json(self) -> str:
        return json.dumps(
            {
                "request": self.request.get_secret_value(),
                "egress_pass": self.egress_pass.get_secret_value(),
                "proxy_url": self.proxy_url,
            }
        )
