"""Makes request values that fit a JSON Schema, and checks values against one.

Runs in the API and the workers, so it never evaluates patterns from an uploaded description (a bad one can
take forever) and limits how often references are followed.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Literal, Mapping, Set, Tuple

from jsonschema import Draft202012Validator
from jsonschema.validators import extend
from qa_agentos.runner.http_plan import fill, variables_in
from referencing import Registry

_MAX_DEPTH = 12
_MAX_STEPS = 3_000
_MAX_REFS = 3_000
#: For all work on one API description.
_MAX_TOTAL_REFS = 500_000
_MAX_ITEMS = 20
_MAX_TEXT = 5_000
_PREFIX = "#/$defs/"
#: Keywords whose value is not a schema.
_DATA = frozenset({"examples", "default", "const", "enum", "required"})
_FORMATS: Mapping[str, str] = {
    "email": "qa-{{unique}}@example.com",
    "uuid": "3f2b8c1e-5d4a-4f6b-9c7d-1a2b3c4d5e6f",
    "date": "2030-01-15",
    "date-time": "2030-01-15T10:30:00Z",
    "time": "10:30:00Z",
    "uri": "https://example.com/",
    "url": "https://example.com/",
    "hostname": "example.com",
    "ipv4": "192.0.2.1",
    "ipv6": "2001:db8::1",
    "byte": "dGVzdA==",
}


class NoValueError(Exception):
    """No fitting value can be made. The message completes "cannot be tested: ..."."""


Direction = Literal["request", "response"]


def adapt(schema: Any, direction: Direction) -> Any:
    """``readOnly`` fields are not part of requests and ``writeOnly`` fields not of responses."""
    if isinstance(schema, list):
        return [adapt(item, direction) for item in schema]
    if not isinstance(schema, dict):
        return schema
    left_out = "readOnly" if direction == "request" else "writeOnly"
    result = {
        key: value if key in _DATA else adapt(value, direction)
        for key, value in schema.items()
        if key != "properties"
    }
    properties = schema.get("properties")
    if isinstance(properties, dict):
        hidden = {name for name, item in properties.items() if isinstance(item, dict) and item.get(left_out) is True}
        result["properties"] = {name: adapt(item, direction) for name, item in properties.items()}
        if "required" in result:
            result["required"] = [name for name in result["required"] if name not in hidden]
    return result


def used_schemas(schemas: Mapping[str, Any], *roots: Any) -> Dict[str, Any]:
    """The shared schemas that the given ones refer to, directly or not."""
    found: Dict[str, Any] = {}
    waiting: List[Any] = list(roots)
    while waiting:
        item = waiting.pop()
        if isinstance(item, list):
            waiting += item
        elif isinstance(item, dict):
            ref = item.get("$ref")
            if isinstance(ref, str) and ref.startswith(_PREFIX):
                name = ref[len(_PREFIX) :]
                if name not in found and name in schemas:
                    found[name] = schemas[name]
                    waiting.append(schemas[name])
            waiting += item.values()
    return dict(sorted(found.items()))


def _without_patterns(schema: Any) -> Any:
    if isinstance(schema, list):
        return [_without_patterns(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    dropped = {"pattern", "patternProperties"}
    if "patternProperties" in schema:
        dropped |= {"additionalProperties", "unevaluatedProperties"}
    return {
        key: {name: _without_patterns(item) for name, item in value.items()}
        if key == "properties" and isinstance(value, dict)
        else value
        if key in _DATA
        else _without_patterns(value)
        for key, value in schema.items()
        if key not in dropped
    }


class TooComplexError(Exception):
    pass


class Values:
    """Values for requests to one API."""

    def __init__(self, schemas: Mapping[str, Any]) -> None:
        self._schemas = {name: adapt(schema, "request") for name, schema in schemas.items()}
        self._checkable = {name: _without_patterns(schema) for name, schema in self._schemas.items()}
        self._steps = 0
        self._refs = 0
        self._total_refs = 0

        def count_refs(validator: Any, ref: Any, instance: Any, schema: Any) -> Any:
            self._refs += 1
            self._total_refs += 1
            if self._refs > _MAX_REFS or self._total_refs > _MAX_TOTAL_REFS:
                raise TooComplexError
            yield from Draft202012Validator.VALIDATORS["$ref"](validator, ref, instance, schema)

        self._validator: Any = extend(Draft202012Validator, {"$ref": count_refs})
        #: By identity of the schema, which is kept so that its id stays taken.
        self._prepared: Dict[int, Tuple[Any, Any]] = {}

    def _validator_for(self, schema: Any) -> Any:
        known = self._prepared.get(id(schema))
        if known is None:
            complete = _without_patterns(adapt(schema, "request"))
            if isinstance(complete, dict):
                complete = {"$defs": used_schemas(self._checkable, complete), **complete}
            known = self._prepared[id(schema)] = (schema, self._validator(complete, registry=Registry()))
        return known[1]

    # ----------------------------------------------------------------- checking

    def problems(self, schema: Any, value: Any) -> List[str]:
        """Why the value does not fit, in short. Texts with ``{{variables}}`` may become anything."""
        has_variables = bool(variables_in(value))
        self._refs = 0
        found: List[str] = []
        try:
            for error in self._validator_for(schema).iter_errors(value):
                if has_variables and (variables_in(error.instance) or error.validator in ("anyOf", "oneOf", "not", "if")):
                    continue
                found.append(f"{error.json_path}: {error.message[:200]}")
                if len(found) == 5:
                    break
        except (TooComplexError, RecursionError):
            return ["the schema is too complex to check"]
        return found

    def fits(self, schema: Any, value: Any) -> bool:
        return not self.problems(schema, fill(value, {"unique": "0123456789ab"}))

    # ----------------------------------------------------------------- making

    def resolve(self, schema: Any) -> Dict[str, Any]:
        """The schema with its references, ``allOf`` and first alternative merged into one object."""
        self._steps = 0
        return self._merge(schema, 0)

    def make(self, schema: Any) -> Any:
        """A value that fits. Raises :class:`NoValueError`."""
        self._steps = 0
        value = self._make(schema, 0)
        if not self.fits(schema, value):
            raise NoValueError("no fitting example could be made; add one to the description")
        return value

    def _step(self, depth: int) -> None:
        self._steps += 1
        if depth > _MAX_DEPTH or self._steps > _MAX_STEPS:
            raise NoValueError("its schema is nested too deeply")

    def _merge(self, schema: Any, depth: int) -> Dict[str, Any]:
        self._step(depth)
        if schema is False:
            raise NoValueError("its schema allows no value")
        if not isinstance(schema, dict):
            return {}
        result = {key: value for key, value in schema.items() if key not in ("$ref", "allOf", "anyOf", "oneOf")}
        parts: List[Any] = []
        if "$ref" in schema:
            parts.append(self._schemas.get(str(schema["$ref"])[len(_PREFIX) :], {}))
        parts += schema.get("allOf", [])
        for keyword in ("oneOf", "anyOf"):
            if options := [o for o in schema.get(keyword, []) if not (isinstance(o, dict) and o.get("type") == "null")]:
                parts.append(options[0])
        for part in parts:
            merged = self._merge(part, depth + 1)
            properties = {**merged.get("properties", {}), **result.get("properties", {})}
            required = [*dict.fromkeys([*merged.get("required", []), *result.get("required", [])])]
            result = {**merged, **result}
            if properties:
                result["properties"] = properties
            if required:
                result["required"] = required
        return result

    def _make(self, schema: Any, depth: int) -> Any:
        found = self._merge(schema, depth)
        if "const" in found:
            return found["const"]
        for example in (*found.get("examples", []), *([found["default"]] if "default" in found else [])):
            if self.fits(schema, example):
                return example
        if "enum" in found:
            return next((value for value in found["enum"] if value is not None), None)
        kind = _kind(found)
        if kind == "object":
            return self._object(found, depth)
        if kind == "array":
            size = max(found.get("minItems", 0), min(1, found.get("maxItems", 1)))
            if size > _MAX_ITEMS:
                raise NoValueError("its list would be too long")
            return [self._make(found.get("items", {}), depth + 1) for _ in range(size)]
        if kind in ("integer", "number"):
            return _number(found, kind)
        return {"boolean": True, "null": None}[kind] if kind in ("boolean", "null") else _text(found)

    def _object(self, schema: Dict[str, Any], depth: int) -> Dict[str, Any]:
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        result = {name: self._make(properties.get(name, {}), depth + 1) for name in required}
        for name, item in properties.items():
            # Optional fields only if the description shows what belongs there.
            if name not in result and isinstance(item, dict) and item.get("readOnly") is not True and item.get("examples"):
                if self.fits(item, item["examples"][0]):
                    result[name] = item["examples"][0]
        return result


def _kind(schema: Mapping[str, Any]) -> str:
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), "null")
    if isinstance(kind, str):
        return kind
    if "properties" in schema or "required" in schema or "additionalProperties" in schema:
        return "object"
    if "items" in schema or "minItems" in schema:
        return "array"
    keys: Set[str] = set(schema)
    return "number" if keys & {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"} else "string"


def _number(schema: Mapping[str, Any], kind: str) -> Any:
    step = schema.get("multipleOf") or 1
    if "minimum" in schema:
        value = schema["minimum"]
    elif "exclusiveMinimum" in schema:
        value = schema["exclusiveMinimum"] + step
    elif "maximum" in schema:
        value = min(step, schema["maximum"])
    elif "exclusiveMaximum" in schema:
        value = min(step, schema["exclusiveMaximum"] - step)
    else:
        value = step
    if "multipleOf" in schema:
        value = math.ceil(value / step) * step
    return math.ceil(value) if kind == "integer" else value


def _text(schema: Mapping[str, Any]) -> str:
    if "pattern" in schema:
        raise NoValueError("it needs text in a special format; add an example to the description")
    low, high = schema.get("minLength", 0), schema.get("maxLength")
    if low > _MAX_TEXT:
        raise NoValueError("its text would be too long")
    value = _FORMATS.get(str(schema.get("format")), "test")
    if value == "test":
        value = value.ljust(low, "x")
        return value if high is None else value[:high]
    return value
