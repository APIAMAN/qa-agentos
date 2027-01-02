"""Turns an OpenAPI 3.0 or 3.1 document into a list of operations with plain JSON Schemas.

Nothing outside the document is ever loaded. All schemas become JSON Schema 2020-12, with the shared ones
in ``ApiDescription.schemas`` (``#/$defs/<name>``). Only known keywords are kept.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Literal, Mapping, Optional, Set, Tuple
from urllib.parse import unquote

from pydantic import BaseModel, ConfigDict
from qa_agentos.modules.api_specs.problems import MAX_PROBLEMS, SpecInvalidError, SpecProblem, refuse
from qa_agentos.modules.api_specs.reader import read_document

MAX_OPERATIONS = 500
MAX_WARNINGS = 100
_MAX_PATTERN = 500
_MAX_REF_STEPS = 20
METHODS = ("get", "head", "options", "post", "put", "patch", "delete")
#: Set by the test runner itself, never by a parameter.
RESERVED_HEADERS = frozenset({
    "authorization", "proxy-authorization", "cookie", "host", "content-length", "content-type", "accept",
    "transfer-encoding", "connection", "upgrade", "te", "trailer", "expect", "keep-alive", "proxy-connection",
})  # fmt: skip

Json = Dict[str, Any]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Parameter(_Model):
    name: str
    location: Literal["path", "query", "header"]
    required: bool
    #: How lists are written in a query: repeated, or separated by commas.
    explode: bool = True
    json_schema: Any
    examples: List[Any] = []


class RequestBody(_Model):
    required: bool
    content_type: str
    json_schema: Any
    examples: List[Any] = []


class ResponseSpec(_Model):
    #: ``200``, ``2XX`` or ``default``.
    status: str
    #: Of the JSON content, if the response has any.
    json_schema: Any = None
    has_schema: bool = False


class SecurityNeed(_Model):
    scheme: str
    scopes: List[str] = []


class SecurityScheme(_Model):
    kind: Literal["api_key", "bearer", "basic", "unsupported"]
    #: ``api_key``: where the key goes.
    location: Optional[Literal["header", "query", "cookie"]] = None
    name: Optional[str] = None
    #: ``bearer``: where a client id and secret can be exchanged for a token.
    token_url: Optional[str] = None


class Operation(_Model):
    operation_id: str
    method: str
    path: str
    summary: str = ""
    description: str = ""
    tags: List[str] = []
    parameters: List[Parameter] = []
    body: Optional[RequestBody] = None
    responses: List[ResponseSpec] = []
    #: Any one of these is enough; each needs all of its schemes. An empty one means "no login".
    security: List[List[SecurityNeed]] = []
    #: Why requests to this operation cannot be built. Empty if they can.
    unsupported: List[str] = []

    @property
    def path_parameters(self) -> List[Parameter]:
        return [p for p in self.parameters if p.location == "path"]


class ApiDescription(_Model):
    title: str
    api_version: str
    openapi_version: str
    #: As written; may be relative. Only the path matters: the target decides which address is tested.
    servers: List[str] = []
    security_schemes: Dict[str, SecurityScheme] = {}
    schemas: Dict[str, Any] = {}
    operations: List[Operation]
    warnings: List[str] = []


def parse_openapi(text: str) -> ApiDescription:
    """Raises :class:`SpecInvalidError` with everything that is wrong, up to a limit."""
    return _Parser(read_document(text)).parse()


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _names(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _is(kind: type) -> Callable[[Any], bool]:
    return lambda value: isinstance(value, kind)


_TYPES = frozenset({"null", "boolean", "object", "array", "number", "integer", "string"})


def _type(value: Any) -> bool:
    found = value if isinstance(value, list) else [value]
    return bool(found) and all(isinstance(item, str) and item in _TYPES for item in found)


#: Keywords that are copied, and what their value must look like.
_COPIED: Mapping[str, Tuple[Callable[[Any], bool], str]] = {
    "type": (_type, "a JSON type"),
    "enum": (lambda v: isinstance(v, list) and bool(v), "a list with at least one value"),
    "const": (lambda v: True, ""),
    "default": (lambda v: True, ""),
    "format": (_is(str), "text"),
    "required": (_names, "a list of names"),
    "readOnly": (_is(bool), "true or false"),
    "writeOnly": (_is(bool), "true or false"),
    "uniqueItems": (_is(bool), "true or false"),
    "dependentRequired": (lambda v: isinstance(v, dict) and all(map(_names, v.values())), "lists of names"),
    **{k: (_number, "a number") for k in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")},
    "multipleOf": (lambda v: _number(v) and v > 0, "a number above 0"),
    **{
        k: (_count, "a whole number")
        for k in ("minLength", "maxLength", "minItems", "maxItems", "minProperties", "maxProperties", "minContains", "maxContains")
    },
}
_ONE = ("items", "additionalProperties", "not", "contains", "propertyNames", "if", "then", "else", "unevaluatedProperties", "unevaluatedItems")
_MANY = ("allOf", "anyOf", "oneOf", "prefixItems")
_NAMED = ("properties", "patternProperties", "dependentSchemas")


class _Parser:
    def __init__(self, document: Json) -> None:
        self._doc = document
        self._problems: List[SpecProblem] = []
        self._warnings: List[str] = []
        self._def_names: Dict[str, str] = {}
        self._waiting: List[Tuple[str, Any, str]] = []
        self._old = False  # OpenAPI 3.0

    # ----------------------------------------------------------------- problems and references

    def _problem(self, code: str, path: str, message: str) -> None:
        self._problems.append(SpecProblem(code=code, path=path or "/", message=message[:500]))
        if len(self._problems) >= MAX_PROBLEMS:
            raise SpecInvalidError(self._problems)

    def _warn(self, message: str) -> None:
        if len(self._warnings) < MAX_WARNINGS and message not in self._warnings:
            self._warnings.append(message[:300])

    def _lookup(self, ref: Any, path: str) -> Any:
        """What a reference points to, or ``None`` after reporting a problem."""
        if not isinstance(ref, str) or not ref.startswith("#/"):
            self._problem("EXTERNAL_REF", path, f"References to other files or addresses are not supported: {str(ref)[:200]}")
            return None
        found: Any = self._doc
        for part in ref[2:].split("/"):
            part = unquote(part).replace("~1", "/").replace("~0", "~")
            if isinstance(found, dict) and part in found:
                found = found[part]
            elif isinstance(found, list) and part.isascii() and part.isdigit() and len(part) < 7 and int(part) < len(found):
                found = found[int(part)]
            else:
                found = None
                break
        if found is None:
            self._problem("REF_NOT_FOUND", path, f"The reference {ref[:200]} does not exist or is empty.")
        return found

    def _resolve(self, value: Any, path: str) -> Optional[Json]:
        """An object, following references. ``None`` after reporting a problem."""
        for _ in range(_MAX_REF_STEPS):
            if not isinstance(value, dict):
                self._problem("INVALID_STRUCTURE", path, "An object is expected here.")
                return None
            if "$ref" not in value:
                return value
            ref = value["$ref"]
            value = self._lookup(ref, path)
            if value is None:
                return None
        self._problem("REF_LOOP", path, "The references form a loop or are too long.")
        return None

    def _object(self, parent: Json, key: str, path: str) -> Json:
        value = parent.get(key)
        if value is None:
            return {}
        if not isinstance(value, dict):
            self._problem("INVALID_STRUCTURE", f"{path}/{key}", "An object is expected here.")
            return {}
        return value

    def _list(self, parent: Json, key: str, path: str) -> List[Any]:
        value = parent.get(key)
        if value is None:
            return []
        if not isinstance(value, list):
            self._problem("INVALID_STRUCTURE", f"{path}/{key}", "A list is expected here.")
            return []
        return value

    # ----------------------------------------------------------------- schemas

    def _def_name(self, ref: str, path: str) -> Optional[str]:
        if ref in self._def_names:
            return self._def_names[ref]
        target = self._lookup(ref, path)
        if target is None:
            return None
        base = re.sub(r"[^A-Za-z0-9_.-]", "_", ref.rsplit("/", 1)[-1])[:80] or "schema"
        name, taken, number = base, set(self._def_names.values()), 2
        while name in taken:
            name, number = f"{base}_{number}", number + 1
        self._def_names[ref] = name
        self._waiting.append((name, target, ref[1:]))
        return name

    def _schema(self, source: Any, path: str) -> Any:
        if isinstance(source, bool) and not self._old:
            return source
        if not isinstance(source, dict):
            self._problem("INVALID_SCHEMA", path, "A schema must be an object.")
            return {}
        result: Json = {}
        if "$ref" in source:
            name = self._def_name(source["$ref"], path) if isinstance(source["$ref"], str) else self._lookup(source["$ref"], path)
            result["$ref"] = f"#/$defs/{name}"
            if self._old:
                return result  # 3.0 ignores everything next to a reference
        for keyword in ("$id", "$dynamicRef", "$recursiveRef"):
            if keyword in source:
                self._problem("UNSUPPORTED_SCHEMA", f"{path}/{keyword}", f"The keyword {keyword} is not supported.")
        for keyword, (is_valid, expected) in _COPIED.items():
            if keyword not in source or (self._old and keyword in ("exclusiveMinimum", "exclusiveMaximum")):
                continue
            if is_valid(source[keyword]):
                result[keyword] = source[keyword]
            else:
                self._problem("INVALID_SCHEMA", f"{path}/{keyword}", f"'{keyword}' must be {expected}.")
        for keyword in _ONE:
            if keyword in source:
                value = source[keyword]
                if self._old and keyword == "additionalProperties" and isinstance(value, bool):
                    result[keyword] = value
                else:
                    result[keyword] = self._schema(value, f"{path}/{keyword}")
        for keyword in _MANY:
            if keyword in source:
                items = self._list(source, keyword, path)
                if items:
                    result[keyword] = [self._schema(item, f"{path}/{keyword}/{i}") for i, item in enumerate(items)]
        for keyword in _NAMED:
            if keyword in source:
                named = self._object(source, keyword, path)
                result[keyword] = {
                    name: self._schema(item, f"{path}/{keyword}/{_escape(name)}")
                    for name, item in named.items()
                    if keyword != "patternProperties" or self._usable_pattern(name, path)
                }
        if "pattern" in source and self._usable_pattern(source["pattern"], path):
            result["pattern"] = source["pattern"]
        if isinstance(source.get("description"), str):
            result["description"] = source["description"][:300]
        examples = source["examples"] if isinstance(source.get("examples"), list) else []
        if "example" in source:
            examples = [source["example"], *examples]
        if examples:
            result["examples"] = examples[:3]
        return self._modernize(source, result) if self._old else result

    def _usable_pattern(self, pattern: Any, path: str) -> bool:
        """Only compiled here. Patterns run nowhere but in the test runner: a bad one can take forever."""
        if not isinstance(pattern, str):
            self._problem("INVALID_SCHEMA", f"{path}/pattern", "'pattern' must be text.")
            return False
        try:
            if len(pattern) <= _MAX_PATTERN:
                re.compile(pattern)
                return True
        except (re.error, OverflowError, RecursionError):
            pass
        self._warn(f"The pattern at {path} cannot be used and is not checked.")
        return False

    @staticmethod
    def _modernize(source: Json, result: Json) -> Json:
        """OpenAPI 3.0 has its own forms of these."""
        for limit, exclusive in (("minimum", "exclusiveMinimum"), ("maximum", "exclusiveMaximum")):
            if source.get(exclusive) is True and limit in result:
                result[exclusive] = result.pop(limit)
        if source.get("nullable") is True:
            if isinstance(result.get("type"), str):
                result["type"] = [result["type"], "null"]
                if "enum" in result and None not in result["enum"]:
                    result["enum"] = [*result["enum"], None]
            elif "type" not in result and any(k in result for k in ("allOf", "anyOf", "oneOf", "enum")):
                return {"anyOf": [result, {"type": "null"}]}
        return result

    # ----------------------------------------------------------------- operations

    def parse(self) -> ApiDescription:
        version = self._doc.get("openapi")
        if "swagger" in self._doc:
            raise refuse("UNSUPPORTED_VERSION", "Swagger 2.0 is not supported. Convert the file to OpenAPI 3.", "/swagger")
        if not isinstance(version, str) or not re.fullmatch(r"3\.[01]\.\d{1,3}(-.{1,20})?", version):
            raise refuse("UNSUPPORTED_VERSION", "'openapi' must be a 3.0 or 3.1 version, for example 3.1.0.", "/openapi")
        self._old = version.startswith("3.0")
        info = self._object(self._doc, "info", "")
        title, api_version = info.get("title"), info.get("version")
        if not isinstance(title, str) or not title.strip():
            self._problem("MISSING_FIELD", "/info/title", "The API needs a title.")
        if not isinstance(api_version, (str, int, float)):
            self._problem("MISSING_FIELD", "/info/version", "The API needs a version.")
        schemes = self._security_schemes()
        operations = self._operations(schemes)
        schemas: Dict[str, Any] = {}
        while self._waiting:
            name, source, path = self._waiting.pop()
            schemas[name] = self._schema(source, path)
        if not operations and not self._problems:
            self._problem("NO_OPERATIONS", "/paths", "The document describes no operations.")
        if self._problems:
            raise SpecInvalidError(self._problems)
        return ApiDescription(
            title=str(title).strip()[:200],
            api_version=str(api_version)[:100],
            openapi_version=version,
            servers=self._servers(),
            security_schemes=schemes,
            schemas=dict(sorted(schemas.items())),
            operations=operations,
            warnings=self._warnings,
        )

    def _servers(self) -> List[str]:
        servers: List[str] = []
        for server in self._doc["servers"] if isinstance(self._doc.get("servers"), list) else []:
            if not isinstance(server, dict) or not isinstance(server.get("url"), str):
                continue
            url = server["url"]
            variables = server.get("variables")
            for name, variable in (variables if isinstance(variables, dict) else {}).items():
                if isinstance(variable, dict):
                    url = url.replace("{" + name + "}", str(variable.get("default", "")))
            servers.append(url[:500])
        return servers[:20]

    def _security_schemes(self) -> Dict[str, SecurityScheme]:
        path = "/components/securitySchemes"
        schemes: Dict[str, SecurityScheme] = {}
        for name, source in self._object(self._object(self._doc, "components", ""), "securitySchemes", "/components").items():
            scheme = self._resolve(source, f"{path}/{_escape(name)}")
            if scheme is not None:
                schemes[name] = self._security_scheme(name, scheme, f"{path}/{_escape(name)}")
        return schemes

    def _security_scheme(self, name: str, scheme: Json, path: str) -> SecurityScheme:
        kind, http = scheme.get("type"), str(scheme.get("scheme", "")).lower()
        if kind == "apiKey":
            key, location = scheme.get("name"), scheme.get("in")
            if not isinstance(key, str) or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z\[\]-]{1,200}", key) or location not in ("header", "query", "cookie"):
                self._problem("INVALID_SECURITY_SCHEME", path, "An API key needs a valid 'name' and 'in'.")
                return SecurityScheme(kind="unsupported")
            if location == "header" and key.lower() in RESERVED_HEADERS - {"authorization"}:
                self._problem("INVALID_SECURITY_SCHEME", path, f"An API key cannot be sent in the header {key}.")
            return SecurityScheme(kind="api_key", location=location, name=key)
        if kind == "http" and http in ("bearer", "basic"):
            return SecurityScheme(kind="bearer" if http == "bearer" else "basic")
        if kind in ("oauth2", "openIdConnect"):
            flows = scheme.get("flows")
            flow = flows.get("clientCredentials") if isinstance(flows, dict) else None
            token_url = flow.get("tokenUrl") if isinstance(flow, dict) else None
            if flow is not None and not isinstance(token_url, str):
                self._problem("INVALID_SECURITY_SCHEME", path, "The clientCredentials flow needs a 'tokenUrl'.")
            return SecurityScheme(kind="bearer", token_url=token_url if isinstance(token_url, str) else None)
        self._warn(f"The login method '{name}' is not supported.")
        return SecurityScheme(kind="unsupported")

    def _operations(self, schemes: Dict[str, SecurityScheme]) -> List[Operation]:
        operations: List[Operation] = []
        given: Dict[str, str] = {}
        keys: Set[str] = set()
        for path, source in self._object(self._doc, "paths", "").items():
            at = f"/paths/{_escape(path)}"
            if path.startswith("x-"):
                continue
            if not re.fullmatch(r"/[\x21-\x7e]{0,499}", path) or re.search(r"[?#\\]", path):
                self._problem("INVALID_PATH", at, "A path must start with / and contain no spaces, ? or #.")
                continue
            item = self._resolve(source, at)
            if item is None:
                continue
            if "servers" in item:
                self._warn(f"The servers of {path} are ignored: the target decides which address is tested.")
            if "trace" in item:
                self._warn(f"TRACE {path} is ignored.")
            for method in METHODS:
                if method not in item:
                    continue
                where = f"{at}/{method}"
                if not isinstance(item[method], dict):
                    self._problem("INVALID_STRUCTURE", where, "An object is expected here.")
                    continue
                if len(operations) >= MAX_OPERATIONS:
                    raise refuse("TOO_LARGE", f"The document describes more than {MAX_OPERATIONS} operations.", "/paths")
                original = item[method].get("operationId")
                if isinstance(original, str) and original in given:
                    self._problem("DUPLICATE_OPERATION_ID", f"{where}/operationId", f"'{original[:100]}' is also used at {given[original]}.")
                elif isinstance(original, str):
                    given[original] = where
                key = _key(original if isinstance(original, str) else f"{method}{path}", keys)
                operations.append(self._operation(key, method, path, item, where, at, schemes))
        return operations

    def _operation(
        self, key: str, method: str, path: str, item: Json, where: str, at: str, schemes: Dict[str, SecurityScheme]
    ) -> Operation:
        source = item[method]
        unsupported: List[str] = []
        parameters = self._parameters(item, source, at, where, unsupported)
        declared = {p.name for p in parameters if p.location == "path"}
        in_path = set(re.findall(r"\{([^{}]+)\}", path))
        for name in sorted(in_path - declared):
            self._problem("PATH_PARAMETER_MISSING", where, f"The path parameter '{name[:100]}' is not described.")
        parameters = [p for p in parameters if p.location != "path" or p.name in in_path]
        tags = source.get("tags")
        return Operation(
            operation_id=key,
            method=method.upper(),
            path=path,
            summary=_text(source.get("summary"), 300),
            description=_text(source.get("description"), 1000),
            tags=[t[:100] for t in tags if isinstance(t, str)][:10] if isinstance(tags, list) else [],
            parameters=parameters,
            body=self._body(source, where, unsupported),
            responses=self._responses(source, where),
            security=self._security(source, where, schemes),
            unsupported=unsupported,
        )

    def _parameters(self, item: Json, source: Json, at: str, where: str, unsupported: List[str]) -> List[Parameter]:
        found: Dict[Tuple[str, str], Parameter] = {}
        for parent, place in ((item, at), (source, where)):
            for index, entry in enumerate(self._list(parent, "parameters", place)):
                path = f"{place}/parameters/{index}"
                parameter = self._resolve(entry, path)
                if parameter is None:
                    continue
                name, location = parameter.get("name"), parameter.get("in")
                if not isinstance(name, str) or not name or location not in ("path", "query", "header", "cookie"):
                    self._problem("INVALID_PARAMETER", path, "A parameter needs a 'name' and a valid 'in'.")
                    continue
                required = parameter.get("required") is True
                if location == "path" and not required:
                    self._problem("INVALID_PARAMETER", path, f"The path parameter '{name[:100]}' must be required.")
                if location == "header" and name.lower() in RESERVED_HEADERS:
                    continue  # OpenAPI says to ignore most of them; the login comes from the security schemes
                style = parameter.get("style", "form" if location in ("query", "cookie") else "simple")
                reason = ""
                if location == "cookie":
                    reason = f"the cookie parameter '{name}'"
                elif "schema" not in parameter and "content" in parameter:
                    reason = f"the format of parameter '{name}'"
                elif style != ("form" if location == "query" else "simple"):
                    reason = f"the style of parameter '{name}'"
                elif location == "header" and not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,200}", name):
                    reason = f"the header name '{name}'"
                if reason:
                    if required:
                        unsupported.append(f"{reason[:150]} is not supported")
                    else:
                        self._warn(f"{where}: {reason} is not supported, so it is left out.")
                    continue
                schema = self._schema(parameter.get("schema", {}), f"{path}/schema")
                explode = parameter.get("explode", location == "query")
                found[(name, location)] = Parameter(
                    name=name, location=location, required=required, explode=explode is True, json_schema=schema,
                    examples=self._examples(parameter, path),
                )  # fmt: skip
        return list(found.values())

    def _examples(self, source: Json, path: str) -> List[Any]:
        examples = [source["example"]] if "example" in source else []
        for name, entry in self._object(source, "examples", path).items():
            example = self._resolve(entry, f"{path}/examples/{_escape(name)}")
            if example is not None and "value" in example:
                examples.append(example["value"])
        return examples[:3]

    def _json_content(self, source: Json, path: str) -> Tuple[Optional[str], Optional[Json], List[str]]:
        content = self._object(source, "content", path)
        kinds = {kind.partition(";")[0].strip().lower(): kind for kind in content}
        for kind, original in kinds.items():
            if kind == "application/json" or kind.endswith("+json"):
                return kind, self._resolve(content[original], f"{path}/content/{_escape(original)}"), list(kinds)
        if "*/*" in kinds:
            return "application/json", self._resolve(content[kinds["*/*"]], f"{path}/content/*~1*"), list(kinds)
        return None, None, list(kinds)

    def _body(self, source: Json, where: str, unsupported: List[str]) -> Optional[RequestBody]:
        if "requestBody" not in source:
            return None
        path = f"{where}/requestBody"
        body = self._resolve(source["requestBody"], path)
        if body is None:
            return None
        kind, media, kinds = self._json_content(body, path)
        form = "application/x-www-form-urlencoded"
        if media is None and form in kinds:
            kind, media = form, self._resolve(body["content"].get(form), f"{path}/content/{_escape(form)}")
        if kind is None or media is None:
            if body.get("required") is True:
                unsupported.append(f"request bodies of type {', '.join(kinds)[:150] or 'unknown'} are not supported")
            return None
        return RequestBody(
            required=body.get("required") is True,
            content_type=kind,
            json_schema=self._schema(media.get("schema", {}), f"{path}/content/{_escape(kind)}/schema"),
            examples=self._examples(media, f"{path}/content/{_escape(kind)}"),
        )

    def _responses(self, source: Json, where: str) -> List[ResponseSpec]:
        responses: List[ResponseSpec] = []
        for status, entry in self._object(source, "responses", where).items():
            path = f"{where}/responses/{_escape(status)}"
            if status.startswith("x-"):
                continue
            if not re.fullmatch(r"[1-5]([0-9]{2}|XX)|default", status):
                self._problem("INVALID_STATUS", path, "A response needs a status such as 200, 4XX or default.")
                continue
            response = self._resolve(entry, path)
            if response is None:
                continue
            kind, media, _ = self._json_content(response, path)
            has_schema = media is not None and "schema" in media
            responses.append(
                ResponseSpec(
                    status=status,
                    has_schema=has_schema,
                    json_schema=self._schema(media["schema"], f"{path}/content/{_escape(kind or '')}/schema") if media and has_schema else None,
                )
            )
        return responses

    def _security(self, source: Json, where: str, schemes: Dict[str, SecurityScheme]) -> List[List[SecurityNeed]]:
        parent, path = (source, where) if "security" in source else (self._doc, "")
        alternatives: List[List[SecurityNeed]] = []
        for index, entry in enumerate(self._list(parent, "security", path)):
            at = f"{path}/security/{index}"
            if not isinstance(entry, dict):
                self._problem("INVALID_STRUCTURE", at, "An object is expected here.")
                continue
            needs = []
            for name, scopes in entry.items():
                if name not in schemes:
                    self._problem("SECURITY_SCHEME_MISSING", at, f"The login method '{name[:100]}' is not described.")
                needs.append(SecurityNeed(scheme=name, scopes=scopes if _names(scopes) else []))
            alternatives.append(needs)
        return alternatives


def _escape(part: str) -> str:
    return part.replace("~", "~0").replace("/", "~1")[:200]


def _text(value: Any, limit: int) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _key(name: str, taken: Set[str]) -> str:
    """A short, unique name that plans and case ids can use."""
    base = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_-")[:60] or "operation"
    key, number = base, 2
    while key in taken:
        key, number = f"{base}_{number}", number + 1
    taken.add(key)
    return key
