from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class TestSuiteCreate(BaseModel):
    __test__ = False  # not a pytest class

    model_config = ConfigDict(extra="forbid")

    name: Name = Field(description="Saving under the same name again adds a version")
    run_id: uuid.UUID = Field(description="The run whose tests are saved")


class TestSuiteResponse(BaseModel):
    __test__ = False  # not a pytest class

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID
    name: str
    version: int
    engine: str
    plan_hash: str
    case_count: int
    target_id: uuid.UUID
    source_run_id: Optional[uuid.UUID]
    created_at: datetime


class TestSuiteListResponse(BaseModel):
    __test__ = False  # not a pytest class

    items: List[TestSuiteResponse]
    total: int
    limit: int
    offset: int


class SuiteCase(BaseModel):
    case_id: str
    #: The requests of the case and its title, in one line.
    description: str


class TestSuiteDetail(TestSuiteResponse):
    cases: List[SuiteCase]


class SuiteRunCreate(BaseModel):
    """Everything is optional: by default the suite runs where its plan ran first."""

    model_config = ConfigDict(extra="forbid")

    target_id: Optional[uuid.UUID] = None
    base_url: Optional[str] = Field(default=None, max_length=1000)
    credentials: Dict[str, str] = {}
    token_url: Optional[str] = Field(default=None, max_length=1000)
