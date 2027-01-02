from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints
from qa_agentos.execution_contracts import CredentialKind, ExecutionLimits

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Environment = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]


class TargetCreate(BaseModel):
    """Addresses, methods and limits are checked by the execution contracts."""

    model_config = ConfigDict(extra="forbid")

    name: Name
    environment: Environment = Field(description="For example staging or local")
    description: Optional[str] = Field(default=None, max_length=2000)
    allowed_origins: List[str] = Field(description="http(s)://host[:port], the only addresses tests may reach")
    allowed_methods: List[str] = ["GET", "HEAD", "OPTIONS"]
    allow_private_network: bool = False
    allow_state_changes: bool = Field(default=False, description="Tests may change data; each plan then needs an approval")
    limits: Dict[str, int] = {}


class TargetUpdate(BaseModel):
    """Only the given fields change."""

    model_config = ConfigDict(extra="forbid")

    name: Optional[Name] = None
    environment: Optional[Environment] = None
    description: Optional[str] = Field(default=None, max_length=2000)
    allowed_origins: Optional[List[str]] = None
    allowed_methods: Optional[List[str]] = None
    allow_private_network: Optional[bool] = None
    allow_state_changes: Optional[bool] = None
    limits: Optional[Dict[str, int]] = None
    is_active: Optional[bool] = None


class TargetResponse(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    name: str
    environment: str
    description: Optional[str]
    allowed_origins: List[str]
    allowed_methods: List[str]
    allow_private_network: bool
    allow_state_changes: bool
    limits: ExecutionLimits
    is_active: bool
    created_at: datetime
    updated_at: datetime


class TargetListResponse(BaseModel):
    items: List[TargetResponse]
    total: int
    limit: int
    offset: int


class CredentialCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="Test plans refer to the credential by this name")
    kind: CredentialKind
    values: Dict[str, SecretStr] = Field(description="Never returned. The fields depend on the kind")
    origins: Optional[List[str]] = Field(default=None, description="Where it may be sent. Default: every address of the target")


class CredentialReplace(BaseModel):
    model_config = ConfigDict(extra="forbid")

    values: Dict[str, SecretStr]


class CredentialResponse(BaseModel):
    """Has no field for the values, on purpose."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    target_id: uuid.UUID
    name: str
    kind: str
    origins: List[str]
    created_at: datetime
    updated_at: datetime


class CredentialListResponse(BaseModel):
    items: List[CredentialResponse]


def error_details(errors: Any) -> List[Dict[str, str]]:
    """Validation errors without the rejected input, which may be a password."""
    return [{"path": "/" + "/".join(str(part) for part in e["loc"]), "message": str(e["msg"])} for e in errors]
