from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, List

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from qa_agentos.modules.api_specs.openapi import Operation
from qa_agentos.modules.api_specs.reader import MAX_CHARACTERS

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class ApiSpecCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name = Field(description="Uploading the same name again adds a version")
    document: str = Field(min_length=1, max_length=MAX_CHARACTERS, description="OpenAPI 3.0 or 3.1, as JSON or YAML text")


class ApiSpecResponse(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    name: str
    version: int
    title: str
    api_version: str
    openapi_version: str
    content_hash: str
    operation_count: int
    servers: List[str]
    #: Names of the login methods.
    security_schemes: List[str]
    warnings: List[str]
    created_at: datetime


class ApiSpecListResponse(BaseModel):
    items: List[ApiSpecResponse]
    total: int
    limit: int
    offset: int


class OperationListResponse(BaseModel):
    #: In the order of the document.
    items: List[Operation]
