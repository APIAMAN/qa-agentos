"""The routine test cases: written by code from the API description, without a model.

For every operation: a valid request, requests with missing or wrong values, values at and beyond the
limits, and requests without a login or with a made-up one.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Dict, Iterator, List, Optional, Sequence, Set, Tuple
from urllib.parse import quote

from qa_agentos.execution_contracts import HttpMethod, TargetPolicy
from qa_agentos.modules.api_specs.openapi import Operation, Parameter
from qa_agentos.modules.api_tests.logins import Logins
from qa_agentos.modules.api_tests.values import NoValueError, Values
from qa_agentos.runner.http_plan import Body, Case, Step, as_text, split_placeholders

FORM = "application/x-www-form-urlencoded"
#: How an API may refuse a wrong request. Login errors and server errors are not among them.
_REFUSED = ("400", "409", "413", "415", "422")
_NO_LOGIN = ("401", "403")
_MAX_PER_RULE = 8
_MAX_LIMITS = 24
_MAX_TEXT = 5_000

# Lower ranks are kept first if there are too many cases.
VALID, NO_LOGIN, WRONG_LOGIN, MISSING, WRONG_TYPE, LIMIT = range(6)


@dataclass(frozen=True)
class RoutineCase:
    rank: int
    case: Case


@dataclass(frozen=True)
class Draft:
    """A request before it is written into the plan."""

    operation: Operation
    #: By name and location.
    values: Dict[Tuple[str, str], Any]
    body: Any = None
    has_body: bool = False
    #: The path names something that probably does not exist.
    made_up_path: bool = False

    def with_value(self, parameter: Parameter, value: Any) -> Draft:
        return replace(self, values={**self.values, (parameter.name, parameter.location): value})

    def without(self, parameter: Parameter) -> Draft:
        return replace(self, values={k: v for k, v in self.values.items() if k != (parameter.name, parameter.location)})

    def with_field(self, name: str, value: Any) -> Draft:
        return replace(self, body={**self.body, name: value})

    def request(self) -> Dict[str, Any]:
        """The fields of a ``Step`` that describe the request."""
        operation = self.operation
        path = operation.path
        query: List[Tuple[str, str]] = []
        headers: Dict[str, str] = {}
        for parameter in operation.parameters:
            key = (parameter.name, parameter.location)
            if key not in self.values:
                continue
            value = self.values[key]
            texts = [as_text(item) for item in value] if isinstance(value, list) else [as_text(value)]
            if parameter.location == "query" and parameter.explode:
                query += [(parameter.name, text) for text in texts]
            elif parameter.location == "query":
                query.append((parameter.name, ",".join(texts)))
            elif parameter.location == "header":
                headers[parameter.name] = ",".join(texts)
            else:
                path = path.replace("{" + parameter.name + "}", encode(",".join(texts)))
        return {
            "operation": operation.operation_id,
            "method": HttpMethod(operation.method),
            "path": path,
            "query": tuple(query),
            "headers": headers,
            "body": Body(content_type=operation.body.content_type, value=self.body) if operation.body and self.has_body else None,
        }


def encode(text: str) -> str:
    """Percent-encoded for a path, except for ``{{variables}}``."""
    return "".join(piece if is_variable else quote(piece, safe="") for piece, is_variable in split_placeholders(text))


def example_for(parameter: Parameter, values: Values) -> Tuple[Any, bool]:
    """A value and whether the description names it."""
    for example in parameter.examples:
        if values.fits(parameter.json_schema, example):
            value, known = example, True
            break
    else:
        value = values.make(parameter.json_schema)
        found = values.resolve(parameter.json_schema)
        known = any(key in found for key in ("examples", "default", "enum", "const"))
    if isinstance(value, dict) or (isinstance(value, list) and any(isinstance(item, (dict, list)) for item in value)):
        raise NoValueError("it is an object")
    if parameter.location == "path" and as_text(value) in ("", ".", ".."):
        raise NoValueError("it would be empty")
    return value, known


def draft_for(operation: Operation, values: Values) -> Draft:
    """A valid request. Raises :class:`NoValueError`."""
    if operation.unsupported:
        raise NoValueError(operation.unsupported[0])
    found: Dict[Tuple[str, str], Any] = {}
    made_up = False
    for parameter in operation.parameters:
        if not parameter.required and not parameter.examples:
            continue
        try:
            value, known = example_for(parameter, values)
        except NoValueError as exc:
            if not parameter.required:
                continue
            raise NoValueError(f"parameter '{parameter.name[:100]}': {exc}") from None
        found[(parameter.name, parameter.location)] = value
        made_up = made_up or (parameter.location == "path" and not known)
    draft = Draft(operation, found, made_up_path=made_up)
    if operation.body is None or not (operation.body.required or operation.method in ("POST", "PUT", "PATCH")):
        return draft
    schema = operation.body.json_schema
    example = next((e for e in operation.body.examples if values.fits(schema, e)), None)
    try:
        return replace(draft, body=example if example is not None else values.make(schema), has_body=True)
    except NoValueError as exc:
        raise NoValueError(f"request body: {exc}") from None


@dataclass
class _Builder:
    values: Values
    logins: Logins
    cases: List[RoutineCase] = field(default_factory=list)
    _ids: Set[str] = field(default_factory=set)
    _sent: Set[str] = field(default_factory=set)

    def add(self, draft: Draft, rank: int, rule: str, title: str, status: Sequence[str], login: Tuple[str, ...], **step: Any) -> None:
        operation = draft.operation
        sent = Step(**draft.request(), auth=login, status=tuple(status), **step)
        # The smallest allowed value is often the example, for instance.
        if (key := sent.model_dump_json()) in self._sent:
            return
        self._sent.add(key)
        base = f"{operation.operation_id}.{rule}"
        name, number = base, 2
        while name in self._ids:
            name, number = f"{base}-{number}", number + 1
        self._ids.add(name)
        self.cases.append(
            RoutineCase(
                rank,
                Case(
                    id=name, title=f"{operation.method} {operation.path[:150]}: {title}"[:300], origin="routine",
                    steps=(sent,),
                ),
            )
        )  # fmt: skip

    def operation(self, operation: Operation, login: Tuple[str, ...]) -> None:
        draft = draft_for(operation, self.values)
        # Only requests that the API has to refuse: a successful one would delete data that the tests did
        # not create, and the next run would no longer find it.
        deletes = operation.method == "DELETE"
        if not deletes:
            self.add(draft, VALID, "valid", "valid request", self._accepted(draft), login)
        if self.logins.needed(operation) and login:
            self.add(draft, NO_LOGIN, "no-login", "without a login", _NO_LOGIN, ())
            self.add(draft, WRONG_LOGIN, "wrong-login", "with a made-up login", _NO_LOGIN, login, invalid_auth=True)
        refused = (*_REFUSED, "404") if operation.path_parameters else _REFUSED
        for rank, drafts in ((MISSING, iter(()) if deletes else self._missing(draft)), (WRONG_TYPE, self._wrong_types(draft))):
            for _, (rule, title, changed) in zip(range(_MAX_PER_RULE), drafts, strict=False):
                self.add(changed, rank, rule, title, refused, login)
        for _, (rule, title, changed, is_valid) in zip(range(_MAX_LIMITS), self._limits(draft), strict=False):
            if deletes and is_valid:
                continue
            self.add(changed, LIMIT, rule, title, self._accepted(changed) if is_valid else refused, login)

    @staticmethod
    def _accepted(draft: Draft) -> List[str]:
        operation = draft.operation
        described = [response.status for response in operation.responses]
        accepted = [status for status in described if status[0] in "23"] or ["2XX"]
        if draft.made_up_path:
            accepted.append("404")  # never there
        if operation.method == "POST" and "409" in described:
            accepted.append("409")  # created by an earlier run
        return accepted

    # Each of these gives: part of the id, title, request.

    def _missing(self, draft: Draft) -> Iterator[Tuple[str, str, Draft]]:
        for parameter in draft.operation.parameters:
            if parameter.required and parameter.location != "path":
                yield f"missing-{_slug(parameter.name)}", f"without the {parameter.location} parameter '{parameter.name[:80]}'", draft.without(parameter)
        body = draft.operation.body
        if body is None or not isinstance(draft.body, dict):
            return
        for name in draft.body:
            changed = replace(draft, body={key: value for key, value in draft.body.items() if key != name})
            if not self.values.fits(body.json_schema, changed.body):
                yield f"missing-{_slug(name)}", f"without the field '{name[:80]}'", changed

    def _wrong_types(self, draft: Draft) -> Iterator[Tuple[str, str, Draft]]:
        for parameter in draft.operation.parameters:
            wrong = "not-a-valid-value"
            if (parameter.name, parameter.location) in draft.values and _is_clearly_wrong(self.values, parameter.json_schema, wrong):
                yield f"type-{_slug(parameter.name)}", f"with a wrong value for '{parameter.name[:80]}'", draft.with_value(parameter, wrong)
        body = draft.operation.body
        if body is None or body.content_type == FORM or not isinstance(draft.body, dict):
            return
        for name in draft.body:
            for value in ("not-a-valid-value", {"unexpected": True}):
                changed = draft.with_field(name, value)
                if not self.values.fits(body.json_schema, changed.body):
                    yield f"type-{_slug(name)}", f"with a wrong value for '{name[:80]}'", changed
                    break

    def _limits(self, draft: Draft) -> Iterator[Tuple[str, str, Draft, bool]]:
        for parameter in draft.operation.parameters:
            for rule, value, is_valid in self._edges(parameter.json_schema):
                if self.values.fits(parameter.json_schema, value) is is_valid and not (parameter.location == "path" and value == ""):
                    yield f"{rule}-{_slug(parameter.name)}", _title(rule, parameter.name), draft.with_value(parameter, value), is_valid
        body = draft.operation.body
        if body is None or not isinstance(draft.body, dict):
            return
        try:
            fields = self.values.resolve(body.json_schema).get("properties", {})
        except NoValueError:
            return
        for name, schema in fields.items():
            if isinstance(schema, dict) and schema.get("readOnly") is True:
                continue
            for rule, value, is_valid in self._edges(schema):
                changed = draft.with_field(name, value)
                if self.values.fits(body.json_schema, changed.body) is is_valid:
                    yield f"{rule}-{_slug(name)}", _title(rule, name), changed, is_valid

    def _edges(self, schema: Any) -> List[Tuple[str, Any, bool]]:
        try:
            found = self.values.resolve(schema)
        except NoValueError:
            return []
        kind = found.get("type")
        kinds = kind if isinstance(kind, list) else [kind]
        if "enum" in found or "const" in found:
            return []
        edges: List[Tuple[str, Any, bool]] = []
        if {"integer", "number"} & set(kinds):
            step = found.get("multipleOf") or 1
            if "maximum" in found:
                edges += [("at-maximum", found["maximum"], True), ("above-maximum", found["maximum"] + step, False)]
            if "minimum" in found:
                edges += [("at-minimum", found["minimum"], True), ("below-minimum", found["minimum"] - step, False)]
        elif "string" in kinds and "format" not in found and "pattern" not in found:
            high, low = found.get("maxLength"), found.get("minLength", 0)
            if high is not None and high <= _MAX_TEXT:
                edges += [("at-maximum", "x" * high, True), ("above-maximum", "x" * (high + 1), False)]
            if 0 < low <= _MAX_TEXT:
                edges += [("at-minimum", "x" * low, True), ("below-minimum", "x" * (low - 1), False)]
        return edges


def _title(rule: str, name: str) -> str:
    return f"{rule.replace('-', ' ')} of '{name[:80]}'"


def _is_clearly_wrong(values: Values, schema: Any, value: str) -> bool:
    """A parameter is always text, so only the kinds of text that cannot be read as the right type count."""
    try:
        found = values.resolve(schema)
    except NoValueError:
        return False
    kind = found.get("type")
    kinds = set(kind if isinstance(kind, list) else [kind])
    return bool(kinds & {"integer", "number", "boolean"}) and "string" not in kinds or ("enum" in found and not values.fits(schema, value))


def _slug(name: str) -> str:
    return "".join(c if c.isascii() and (c.isalnum() or c in "_-") else "_" for c in name)[:40] or "value"


_ORDER = {"GET": 0, "HEAD": 0, "OPTIONS": 0, "POST": 1, "PUT": 2, "PATCH": 2, "DELETE": 3}


def routine_cases(
    operations: Sequence[Operation], policy: TargetPolicy, logins: Logins, values: Values
) -> Tuple[List[RoutineCase], List[str]]:
    """The cases in the order they should run, and a note for everything that is not tested."""
    builder = _Builder(values, logins)
    notes: List[str] = []
    for operation in sorted(operations, key=lambda o: _ORDER[o.method]):
        name = f"{operation.method} {operation.path[:200]}"
        login = logins.default(operation)
        reason: Optional[str] = None
        if not policy.allows_method(operation.method):
            reason = f"the target does not allow the method {operation.method}"
        elif login is None:
            schemes = ", ".join(sorted({need.scheme for needs in operation.security for need in needs}))
            reason = f"the target has no credential for its login ({schemes[:150]})"
        else:
            try:
                builder.operation(operation, login)
            except NoValueError as exc:
                reason = str(exc)
            else:
                if operation.method == "DELETE":
                    notes.append(f"{name} has no routine test of a successful deletion, because it would delete existing data"[:500])
        if reason:
            notes.append(f"{name} has no routine tests: {reason}"[:500])
    return builder.cases, notes
