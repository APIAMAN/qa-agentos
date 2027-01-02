"""The plan format of the HTTP engine: ``TestPlan.body``.

Everything in it is ready to send. The control plane writes it (modules/api_tests) and checks it against the
target. The runner image has only this folder and the contracts, so both sides share the format here.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Dict, List, Literal, Mapping, Optional, Self, Tuple, Union

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from qa_agentos.execution_contracts import HttpMethod
from qa_agentos.execution_contracts.base import Identifier
from qa_agentos.execution_contracts.request import MAX_CASES

FORMAT_VERSION = "1.0"
MAX_STEPS = 8
#: Always available: 12 characters that differ in every execution and case.
UNIQUE = "unique"

_PLACEHOLDER = re.compile(r"\{\{([a-z][a-z0-9_]{0,39})\}\}", re.ASCII)
_PATH_PART = re.compile(r"\.([^.\[\]'\"]{1,200})|\[(-?\d{1,6})\]|\['([^'\\]{1,200})'\]|\[\"([^\"\\]{1,200})\"\]")

VariableName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class Auth(_Model):
    """How one login method of the API is used. Names the credential, never its values."""

    credential: Identifier
    kind: Literal["api_key", "bearer", "basic", "oauth2_client"]
    #: ``api_key``: where the key goes.
    location: Optional[Literal["header", "query", "cookie"]] = None
    name: Optional[Annotated[str, Field(pattern=r"^[!#$%&'*+.^_`|~0-9A-Za-z\[\]-]{1,200}$")]] = None
    #: ``oauth2_client``: where the token comes from.
    token_url: Optional[Annotated[str, Field(max_length=2000)]] = None
    scopes: Tuple[Annotated[str, Field(pattern=r"^[\x21\x23-\x5b\x5d-\x7e]{1,200}$")], ...] = ()

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.kind == "api_key") != (self.location is not None and self.name is not None):
            raise ValueError("only an API key has a location and a name")
        if (self.kind == "oauth2_client") != (self.token_url is not None):
            raise ValueError("only an OAuth client has a token_url")
        return self


class Body(_Model):
    content_type: Annotated[str, Field(pattern=r"^[a-z0-9.+-]+/[a-z0-9.+-]+$", max_length=100)]
    #: Sent as JSON, or as form fields if the content type says so.
    value: JsonValue


Operator = Literal["equals", "not_equals", "exists", "absent", "contains", "at_least", "at_most", "length"]


class Check(_Model):
    """One expectation about the JSON body or a header of the response."""

    source: Literal["json", "header"] = "json"
    #: ``$.items[0].id``, or the header's name.
    path: Annotated[str, Field(min_length=1, max_length=500)]
    op: Operator
    value: JsonValue = None

    @model_validator(mode="after")
    def _check_path(self) -> Self:
        if self.source == "json":
            parse_path(self.path)
        return self


class Step(_Model):
    """One request and what is expected of its response."""

    #: Key in ``HttpPlan.operations``.
    operation: Annotated[str, Field(min_length=1, max_length=100)]
    method: HttpMethod
    #: Appended to ``base_url``. Percent-encoded, except for ``{{variables}}``.
    path: Annotated[str, Field(pattern=r"^/[\x21-\x7e]*$", max_length=2000)]
    query: Annotated[Tuple[Tuple[str, str], ...], Field(max_length=100)] = ()
    headers: Annotated[Dict[str, str], Field(max_length=50)] = {}
    body: Optional[Body] = None
    #: Keys in ``HttpPlan.auth``. Empty: no login.
    auth: Annotated[Tuple[str, ...], Field(max_length=5)] = ()
    #: Send made-up values instead of the credentials.
    invalid_auth: bool = False
    #: Any of these, for example ``200`` or ``4XX``.
    status: Annotated[Tuple[Annotated[str, Field(pattern=r"^[1-5]([0-9]{2}|XX)$")], ...], Field(min_length=1, max_length=20)]
    checks: Annotated[Tuple[Check, ...], Field(max_length=20)] = ()
    max_duration_ms: Optional[Annotated[int, Field(ge=1, le=60_000)]] = None
    #: Values of the response that later steps use: variable name to JSON path.
    save: Annotated[Dict[VariableName, str], Field(max_length=10)] = {}

    @model_validator(mode="after")
    def _check_step(self) -> Self:
        if re.search(r"[?#\\]", self.path):
            raise ValueError("path must not contain ?, # or a backslash")
        for path in self.save.values():
            parse_path(path)
        if UNIQUE in self.save:
            raise ValueError(f"'{UNIQUE}' cannot be saved")
        if self.invalid_auth and not self.auth:
            raise ValueError("invalid_auth needs auth")
        return self


class Case(_Model):
    id: Identifier
    title: Annotated[str, Field(min_length=1, max_length=300)]
    #: ``routine``: written by code from the API description. ``model``: written by the model.
    origin: Literal["routine", "model"]
    steps: Annotated[Tuple[Step, ...], Field(min_length=1, max_length=MAX_STEPS)]


class ExpectedResponse(_Model):
    """What the API description says about a response. ``None``: it has no JSON Schema."""

    json_schema: Union[bool, Dict[str, JsonValue], None] = None


class OperationInfo(_Model):
    #: By status: ``200``, ``2XX`` or ``default``.
    responses: Dict[str, ExpectedResponse] = {}


class HttpPlan(_Model):
    base_url: Annotated[str, Field(pattern=r"^https?://[\x21-\x7e]+$", max_length=1000)]
    auth: Annotated[Dict[str, Auth], Field(max_length=50)] = {}
    operations: Dict[str, OperationInfo]
    #: Shared schemas, referred to as ``#/$defs/<name>``.
    schemas: Dict[str, Union[bool, Dict[str, JsonValue]]] = {}
    cases: Annotated[Tuple[Case, ...], Field(min_length=1, max_length=MAX_CASES)]
    #: What is not tested, and why. Shown with the results.
    notes: Annotated[Tuple[Annotated[str, Field(max_length=500)], ...], Field(max_length=200)] = ()

    @model_validator(mode="after")
    def _check_names(self) -> Self:
        if re.search(r"[?#\\]", self.base_url):
            raise ValueError("base_url must not contain ?, # or a backslash")
        for case in self.cases:
            for step in case.steps:
                if step.operation not in self.operations:
                    raise ValueError(f"case {case.id} uses an unknown operation")
                if not set(self.auth).issuperset(step.auth):
                    raise ValueError(f"case {case.id} uses an unknown login method")
        return self


def parse_path(path: str) -> List[Union[str, int]]:
    """``$.items[0].id`` as its parts. Raises ``ValueError``."""
    parts: List[Union[str, int]] = []
    position = 1
    while path.startswith("$") and position < len(path):
        match = _PATH_PART.match(path, position)
        if match is None:
            break
        name = match[1] or match[3] or match[4]
        parts.append(name if name is not None else int(match[2]))
        position = match.end()
    if not path.startswith("$") or position != len(path):
        raise ValueError(f"'{path[:100]}' is not a JSON path such as $.items[0].id")
    return parts


def variables_in(value: Any) -> List[str]:
    """Every ``{{variable}}`` in text, lists and objects."""
    if isinstance(value, str):
        return _PLACEHOLDER.findall(value)
    if isinstance(value, dict):
        return [name for item in (*value.keys(), *value.values()) for name in variables_in(item)]
    return [name for item in value for name in variables_in(item)] if isinstance(value, (list, tuple)) else []


def as_text(value: Any) -> str:
    """A saved value inside text: ``true`` and ``5`` look as they do in JSON."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return "" if value is None else str(value)


def fill(value: Any, variables: Mapping[str, Any]) -> Any:
    """Insert the variables. A text that is only a variable becomes its value, with its type."""
    if isinstance(value, str):
        whole = _PLACEHOLDER.fullmatch(value)
        if whole and whole[1] in variables:
            return variables[whole[1]]
        return _PLACEHOLDER.sub(lambda m: as_text(variables[m[1]]) if m[1] in variables else m[0], value)
    if isinstance(value, dict):
        return {key: fill(item, variables) for key, item in value.items()}
    return [fill(item, variables) for item in value] if isinstance(value, list) else value


def split_placeholders(text: str) -> List[Tuple[str, bool]]:
    """Pieces of the text, each with whether it is a ``{{variable}}``."""
    pieces: List[Tuple[str, bool]] = []
    position = 0
    for match in _PLACEHOLDER.finditer(text):
        pieces += [(text[position : match.start()], False), (match[0], True)]
        position = match.end()
    return [piece for piece in (*pieces, (text[position:], False)) if piece[0]]
