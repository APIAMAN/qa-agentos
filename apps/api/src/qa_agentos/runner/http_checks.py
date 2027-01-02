"""Compares a response with what the plan and the API description expect. No network, no credentials."""

from __future__ import annotations

import json
import math
from itertools import islice
from typing import Any, List, Mapping, Optional, Tuple

import httpx

from qa_agentos.runner.http_plan import Check, ExpectedResponse, OperationInfo, parse_path

#: Larger answers would take too much of the job's memory once they are read.
MAX_JSON_BYTES = 2_000_000
_MAX_SHOWN = 200
_MISSING = object()


class NotJsonError(Exception):
    """The message is shown to users."""


def read_json(body: bytes) -> Any:
    if len(body) > MAX_JSON_BYTES:
        raise NotJsonError(f"the response body is larger than {MAX_JSON_BYTES} bytes, so it was not checked")
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        raise NotJsonError("the response body is not valid JSON") from None


def show(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= _MAX_SHOWN else text[:_MAX_SHOWN] + "…"


def find(data: Any, path: str) -> Any:
    """The value at the path, or ``_MISSING``."""
    for part in parse_path(path):
        if isinstance(part, int):
            if not isinstance(data, list) or not -len(data) <= part < len(data):
                return _MISSING
            data = data[part]
        elif isinstance(data, dict) and part in data:
            data = data[part]
        else:
            return _MISSING
    return data


def is_found(value: Any) -> bool:
    return value is not _MISSING


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def same(left: Any, right: Any) -> bool:
    """Equality of JSON values: 1 equals 1.0, but not true."""
    if _is_number(left) and _is_number(right):
        return left == right or math.isclose(left, right, rel_tol=1e-9)
    if type(left) is not type(right):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(map(same, left, right))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(same(left[key], right[key]) for key in left)
    return bool(left == right)


def run_check(check: Check, expected: Any, headers: httpx.Headers, body: bytes) -> Tuple[bool, str]:
    """``expected`` is the check's value with its variables filled in."""
    found: Any
    if check.source == "header":
        found = headers.get(check.path, _MISSING)
    else:
        try:
            found = find(read_json(body), check.path)
        except NotJsonError as exc:
            return False, str(exc)
    return _compare(check, expected, found)


def _compare(check: Check, expected: Any, found: Any) -> Tuple[bool, str]:
    where = f"header {check.path}" if check.source == "header" else check.path
    if check.op == "absent":
        return found is _MISSING, f"{where} should not be there"
    if found is _MISSING:
        return False, f"{where} is missing"
    if check.op == "exists":
        return True, ""
    if check.op == "equals":
        return same(found, expected), f"{where} should be {show(expected)}, but is {show(found)}"
    if check.op == "not_equals":
        return not same(found, expected), f"{where} should not be {show(expected)}"
    if check.op == "contains":
        if isinstance(found, str):
            ok = isinstance(expected, str) and expected in found
        elif isinstance(found, dict):
            ok = isinstance(expected, str) and expected in found
        else:
            ok = isinstance(found, list) and any(same(item, expected) for item in found)
        return ok, f"{where} should contain {show(expected)}, but is {show(found)}"
    if check.op == "length":
        size = len(found) if isinstance(found, (str, list, dict)) else None
        return size is not None and same(size, expected), f"{where} should have length {show(expected)}, but has {size}"
    ok = _is_number(found) and _is_number(expected) and (found >= expected if check.op == "at_least" else found <= expected)
    return ok, f"{where} should be {check.op.replace('_', ' ')} {show(expected)}, but is {show(found)}"


def status_matches(status: int, expected: str) -> bool:
    return expected == str(status) or expected == f"{status // 100}XX"


def described_response(operation: OperationInfo, status: int) -> Optional[ExpectedResponse]:
    for key in (str(status), f"{status // 100}XX", "default"):
        if key in operation.responses:
            return operation.responses[key]
    return None


def check_against_description(
    operation: OperationInfo, schemas: Mapping[str, Any], status: int, body: bytes, *, has_body: bool
) -> Optional[Tuple[bool, str]]:
    """``None`` if the description says nothing that could be checked."""
    if not operation.responses:
        return None
    expected = described_response(operation, status)
    if expected is None:
        # Many descriptions leave out error responses; that alone is no finding.
        return None if status >= 400 else (False, f"status {status} is not described")
    if expected.json_schema is None or not has_body:
        return None
    try:
        data = read_json(body)
    except NotJsonError as exc:
        return False, str(exc)
    problems = schema_problems(expected.json_schema, schemas, data)
    return not problems, "; ".join(problems)


def schema_problems(schema: Any, schemas: Mapping[str, Any], data: Any) -> List[str]:
    from jsonschema import Draft202012Validator
    from referencing import Registry
    from referencing.exceptions import Unresolvable

    complete = {"$defs": dict(schemas), **schema} if isinstance(schema, dict) else schema
    # An empty registry: nothing is ever loaded from another address.
    validator = Draft202012Validator(complete, registry=Registry())
    try:
        return [_describe(error) for error in islice(validator.iter_errors(data), 3)]
    except (Unresolvable, RecursionError):
        return ["the schema refers to itself or to something unknown, so the body could not be checked"]


def _describe(error: Any) -> str:
    """Without the value itself, which can be large."""
    place = error.json_path[:_MAX_SHOWN]
    if error.validator in ("required", "additionalProperties", "dependentRequired"):
        return f"{place}: {error.message[:_MAX_SHOWN]}"
    if error.validator in ("type", "enum", "const", "format") or not isinstance(error.validator_value, (dict, list)):
        return f"{place}: should match {error.validator} {show(error.validator_value)}"
    return f"{place}: does not match '{error.validator}'"
