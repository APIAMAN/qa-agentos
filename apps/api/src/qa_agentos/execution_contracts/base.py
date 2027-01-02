"""Shared base models, version rules and errors of the execution contracts."""

from __future__ import annotations

import json
import re
from enum import StrEnum
from typing import Annotated, Any, ClassVar, Dict, List, Optional, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

SCHEMA_VERSION = "1.0"
MAX_MESSAGE_BYTES = 8 * 1024 * 1024

_VERSION = re.compile(r"(0|[1-9]\d{0,3})\.(0|[1-9]\d{0,3})", re.ASCII)

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")]
Sha256Hex = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
ShortText = Annotated[str, Field(max_length=2000)]


class ContractErrorCode(StrEnum):
    MESSAGE_TOO_LARGE = "MESSAGE_TOO_LARGE"
    INVALID_JSON = "INVALID_JSON"
    UNSUPPORTED_VERSION = "UNSUPPORTED_VERSION"
    INVALID_MESSAGE = "INVALID_MESSAGE"
    RESULT_MISMATCH = "RESULT_MISMATCH"


class ContractError(ValueError):
    """A message breaks the contract. Never contains the rejected values, which may be secret."""

    def __init__(self, code: ContractErrorCode, message: str, details: Optional[List[Dict[str, Any]]] = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.details = details or []


def canonical_json(value: Any) -> str:
    """The same value always gives the same text. Raises ``ValueError`` for NaN and infinity."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def version_problem(version: object, *, accept_newer_minor: bool) -> Optional[str]:
    match = _VERSION.fullmatch(version) if isinstance(version, str) else None
    if match is None:
        return "schema_version must look like '1.0'"
    major, minor = int(match[1]), int(match[2])
    supported_major, supported_minor = (int(part) for part in SCHEMA_VERSION.split("."))
    if major != supported_major or (minor > supported_minor and not accept_newer_minor):
        return f"schema_version {major}.{minor} is not supported; this side supports {SCHEMA_VERSION}"
    return None


class StrictModel(BaseModel):
    """Sent to a runner: unknown fields are refused."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False, hide_input_in_errors=True)


class TolerantModel(BaseModel):
    """Sent by a runner: unknown fields are ignored, so a newer runner still works."""

    model_config = ConfigDict(extra="ignore", frozen=True, strict=True, allow_inf_nan=False, hide_input_in_errors=True)


class VersionedMessage(BaseModel):
    """Adds the version field and safe JSON reading and writing to a top-level contract."""

    accept_newer_minor: ClassVar[bool] = False

    schema_version: str = SCHEMA_VERSION

    @field_validator("schema_version")
    @classmethod
    def _check_version(cls, value: str) -> str:
        problem = version_problem(value, accept_newer_minor=cls.accept_newer_minor)
        if problem:
            raise ValueError(problem)
        return value

    @classmethod
    def from_json(cls, data: str | bytes) -> Self:
        """Parse an untrusted message. Raises only :class:`ContractError`."""
        # Errors are raised outside the except blocks: a chained exception would carry the message.
        if len(data) > MAX_MESSAGE_BYTES:
            raise ContractError(ContractErrorCode.MESSAGE_TOO_LARGE, f"message exceeds {MAX_MESSAGE_BYTES} bytes")
        document: Any = None
        try:
            raw = data.encode("utf-8") if isinstance(data, str) else data
            document = json.loads(raw.decode("utf-8"))
            parsed = True
        except (ValueError, RecursionError):
            parsed = False
        if not parsed:
            raise ContractError(ContractErrorCode.INVALID_JSON, "message is not valid JSON")
        if not isinstance(document, dict):
            raise ContractError(ContractErrorCode.INVALID_MESSAGE, "message must be a JSON object")
        problem = version_problem(document.get("schema_version"), accept_newer_minor=cls.accept_newer_minor)
        if problem:
            raise ContractError(ContractErrorCode.UNSUPPORTED_VERSION, problem)
        try:
            return cls.model_validate_json(raw)
        except ValidationError as exc:
            details = [
                {"path": "/" + "/".join(str(part) for part in error["loc"]), "message": error["msg"]}
                for error in exc.errors(include_input=False, include_url=False, include_context=False)
            ]
        raise ContractError(ContractErrorCode.INVALID_MESSAGE, f"{cls.__name__} is not valid", details)

    def to_json(self) -> str:
        """Serialize for sending."""
        return self.model_dump_json()
