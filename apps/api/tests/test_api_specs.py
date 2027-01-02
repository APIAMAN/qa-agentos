"""API descriptions: reading OpenAPI files, and the API that stores them as versions."""

from __future__ import annotations

import json
import subprocess
import sys
import time
import uuid
from typing import Any, Dict, List

import pytest
from httpx import AsyncClient
from qa_agentos.modules.api_specs.openapi import ApiDescription, parse_openapi
from qa_agentos.modules.api_specs.problems import MAX_PROBLEMS, SpecInvalidError
from qa_agentos.modules.api_specs.reader import MAX_CHARACTERS, read_document
from shop_support import SPEC_TEXT
from sqlalchemy.ext.asyncio import AsyncSession
from test_api_key_security import make_key, make_project


def spec(version: str = "3.1.0", operation: Any = None, **more: Any) -> Dict[str, Any]:
    return {
        "openapi": version, "info": {"title": "T", "version": "1"},
        "paths": {"/a": {"get": operation if operation is not None else {"responses": {"200": {"description": "ok"}}}}}, **more,
    }  # fmt: skip


def parse(document: Any) -> ApiDescription:
    return parse_openapi(json.dumps(document))


def problems(document: Any) -> List[Any]:
    with pytest.raises(SpecInvalidError) as found:
        parse_openapi(document if isinstance(document, str) else json.dumps(document))
    return [(p.code, p.path) for p in found.value.problems]


def response_schema(schema: Any, version: str = "3.1.0", **schemas: Any) -> Any:
    content = {"application/json": {"schema": schema}}
    api = parse(spec(version, {"responses": {"200": {"description": "", "content": content}}}, components={"schemas": schemas}))
    return api.operations[0].responses[0].json_schema, api.schemas


# --------------------------------------------------------------------------- what is read


def test_demo_shop_has_the_right_operations():
    api = parse_openapi(SPEC_TEXT)
    assert [(o.operation_id, o.method, o.path) for o in api.operations] == [
        ("listProducts", "GET", "/products"), ("createProduct", "POST", "/products"), ("getProduct", "GET", "/products/{productId}"),
        ("deleteProduct", "DELETE", "/products/{productId}"), ("listOrders", "GET", "/orders"), ("createOrder", "POST", "/orders"),
        ("getOrder", "GET", "/orders/{orderId}"), ("getSalesReport", "GET", "/reports/sales"), ("getMe", "GET", "/me"),
    ]  # fmt: skip
    by_id = {o.operation_id: o for o in api.operations}
    assert by_id["getProduct"].parameters[0].examples == [1] and by_id["getProduct"].parameters[0].required
    assert [r.status for r in by_id["createProduct"].responses] == ["201", "400", "401"]
    assert by_id["createProduct"].body.json_schema == {"$ref": "#/$defs/NewProduct"}
    assert {n: (s.kind, s.name, s.token_url) for n, s in api.security_schemes.items()} == {
        "shopKey": ("api_key", "X-Shop-Key", None), "auditor": ("basic", None, None),
        "staff": ("bearer", None, None), "shopLogin": ("bearer", None, "/oauth/token"),
    }  # fmt: skip
    assert set(api.schemas) == {"NewProduct", "Product", "Order"} and api.warnings == []
    assert parse_openapi(json.dumps(read_document(SPEC_TEXT))) == api


def test_openapi_3_0_schemas_are_converted():
    found, _ = response_schema(
        {
            "type": "object",
            "properties": {
                "a": {"type": "integer", "minimum": 1, "exclusiveMinimum": True, "maximum": 9, "exclusiveMaximum": False},
                "b": {"type": "string", "nullable": True, "enum": ["x"]},
                "c": {"nullable": True, "allOf": [{"$ref": "#/components/schemas/C"}]},
                "d": {"$ref": "#/components/schemas/C", "description": "ignored next to a reference"},
                "e": {"type": "string", "example": "shown"},
            },
        },
        "3.0.3", C={"type": "string"},
    )  # fmt: skip
    assert found["properties"] == {
        "a": {"type": "integer", "exclusiveMinimum": 1, "maximum": 9},
        "b": {"type": ["string", "null"], "enum": ["x", None]},
        "c": {"anyOf": [{"allOf": [{"$ref": "#/$defs/C"}]}, {"type": "null"}]},
        "d": {"$ref": "#/$defs/C"},
        "e": {"type": "string", "examples": ["shown"]},
    }


def test_schema_references_are_kept_apart_and_may_be_recursive():
    found, schemas = response_schema(
        {"$ref": "#/components/schemas/Node"},
        Node={"type": "object", "properties": {"next": {"$ref": "#/components/schemas/Node"}, "other": {"$ref": "#/paths/~1a/get/responses/200/content/application~1json/schema"}}},
        Unused={"type": "nonsense"},
    )
    assert found == {"$ref": "#/$defs/Node"} and set(schemas) == {"Node", "schema"}
    assert schemas["Node"]["properties"]["next"] == {"$ref": "#/$defs/Node"}


def test_shared_parts_path_parameters_and_overrides():
    document = spec(components={
        "parameters": {"Id": {"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}},
        "responses": {"No": {"description": "no"}},
    })  # fmt: skip
    document["paths"] = {"/x/{id}": {
        "parameters": [{"$ref": "#/components/parameters/Id"}, {"name": "q", "in": "query", "schema": {"type": "integer"}}],
        "get": {"parameters": [{"name": "q", "in": "query", "required": True, "schema": {"type": "string"}}], "responses": {"4XX": {"$ref": "#/components/responses/No"}}},
    }}  # fmt: skip
    [operation] = parse(document).operations
    assert [(p.name, p.required, p.json_schema) for p in operation.parameters] == [("id", True, {"type": "integer"}), ("q", True, {"type": "string"})]
    assert operation.operation_id == "get_x_id" and operation.responses[0].status == "4XX"


def test_what_cannot_be_tested_is_named():
    document = spec()
    document["paths"]["/a"]["get"] = {
        "parameters": [
            {"name": "c", "in": "cookie", "required": True, "schema": {}}, {"name": "f", "in": "query", "style": "deepObject", "schema": {}},
            {"name": "Authorization", "in": "header", "required": True, "schema": {}},
        ],
        "requestBody": {"required": True, "content": {"multipart/form-data": {}}}, "security": [{"m": []}],
    }  # fmt: skip
    document["components"] = {"securitySchemes": {"m": {"type": "mutualTLS"}}}
    api = parse(document)
    assert api.operations[0].parameters == []
    assert api.operations[0].unsupported == ["the cookie parameter 'c' is not supported", "request bodies of type multipart/form-data are not supported"]
    assert api.warnings == ["The login method 'm' is not supported.", "/paths/~1a/get: the style of parameter 'f' is not supported, so it is left out."]


def test_unusable_patterns_are_left_out():
    found, _ = response_schema({"type": "string", "pattern": "(?P<unclosed"})
    assert found == {"type": "string"}


# --------------------------------------------------------------------------- what is refused


@pytest.mark.parametrize("document,expected", [
    ("", ("NOT_AN_OBJECT", "/")),
    ("[1]", ("NOT_AN_OBJECT", "/")),
    ("{", ("INVALID_SYNTAX", "/")),
    ("a: b: c", ("INVALID_SYNTAX", "/")),
    ("a: 1\n---\nb: 2", ("INVALID_SYNTAX", "/")),
    ("? [a]\n: 1", ("INVALID_SYNTAX", "/")),
    ("a: *nowhere", ("INVALID_SYNTAX", "/")),
    ("a: &x {b: 1}\nc:\n  <<: *x", ("UNSUPPORTED_YAML", "/")),
    ('{"a": "\\u0000"}', ("INVALID_TEXT", "/")),
    ('{"a": "\\ud800"}', ("INVALID_TEXT", "/")),
    ('{"a": 1e999}', ("INVALID_NUMBER", "/")),
    ({"swagger": "2.0"}, ("UNSUPPORTED_VERSION", "/swagger")),
    ({"openapi": "3.2.0"}, ("UNSUPPORTED_VERSION", "/openapi")),
    ({"openapi": 3.1}, ("UNSUPPORTED_VERSION", "/openapi")),
    ({**spec(), "info": {}}, ("MISSING_FIELD", "/info/title")),
    ({**spec(), "paths": {}}, ("NO_OPERATIONS", "/paths")),
    ({**spec(), "paths": []}, ("INVALID_STRUCTURE", "/paths")),
    ({**spec(), "paths": {"/a": {"get": 1}}}, ("INVALID_STRUCTURE", "/paths/~1a/get")),
    ({**spec(), "paths": {"a b": {}}}, ("INVALID_PATH", "/paths/a b")),
    ({**spec(), "paths": {"/a/{id}": {"get": {}}}}, ("PATH_PARAMETER_MISSING", "/paths/~1a~1{id}/get")),
    ({**spec(), "paths": {"/a": {"$ref": "other.yaml"}}}, ("EXTERNAL_REF", "/paths/~1a")),
    ({**spec(), "paths": {"/a": {"$ref": "#/paths/~1a"}}}, ("REF_LOOP", "/paths/~1a")),
    (spec(operation={"security": [{"nope": []}]}), ("SECURITY_SCHEME_MISSING", "/paths/~1a/get/security/0")),
    (spec(operation={"responses": {"abc": {}}}), ("INVALID_STATUS", "/paths/~1a/get/responses/abc")),
    (spec(operation={"parameters": [{"name": "q", "in": "query", "schema": {"$ref": "https://evil.example/x"}}]}), ("EXTERNAL_REF", "/paths/~1a/get/parameters/0/schema")),
    (spec(operation={"parameters": [{"name": "q", "in": "query", "schema": {"$ref": "#/components/schemas/No"}}]}), ("REF_NOT_FOUND", "/paths/~1a/get/parameters/0/schema")),
    (spec(operation={"parameters": [{"name": "q", "in": "query", "schema": {"type": "strin"}}]}), ("INVALID_SCHEMA", "/paths/~1a/get/parameters/0/schema/type")),
    (spec(operation={"parameters": [{"name": "q", "in": "query", "schema": {"minLength": -1}}]}), ("INVALID_SCHEMA", "/paths/~1a/get/parameters/0/schema/minLength")),
    (spec(components={"securitySchemes": {"k": {"type": "apiKey", "in": "header", "name": "a\r\nb"}}}), ("INVALID_SECURITY_SCHEME", "/components/securitySchemes/k")),
])  # fmt: skip
def test_broken_descriptions_name_the_problem(document, expected):
    assert problems(document)[0] == expected


def test_all_problems_are_reported_up_to_a_limit():
    bad = {"name": "q", "in": "query", "schema": {"type": "x"}}
    assert len(problems(spec(operation={"parameters": [bad, {**bad, "name": "r"}]}))) == 2
    assert len(problems(spec(operation={"parameters": [bad] * 200}))) == MAX_PROBLEMS


def test_duplicate_operation_ids():
    document = spec(operation={"operationId": "same"})
    document["paths"]["/b"] = {"get": {"operationId": "same"}}
    assert problems(document) == [("DUPLICATE_OPERATION_ID", "/paths/~1b/get/operationId")]
    document["paths"]["/b"]["get"]["operationId"] = "same!"  # differs, but not once it is shortened
    assert [o.operation_id for o in parse(document).operations] == ["same", "same_2"]


# --------------------------------------------------------------------------- hostile files


@pytest.mark.parametrize("text,code", [
    ("[" * 300_000, "TOO_DEEP"),
    ("- " * 300_000, "TOO_DEEP"),
    ("{a: " * 300_000, "TOO_DEEP"),
    ('{"a": ' + "[" * 300_000, "TOO_DEEP"),
    ("x" * (MAX_CHARACTERS + 1), "TOO_LARGE"),
    ("a0: &a0 [x]\n" + "".join(f"a{i}: &a{i} [*a{i - 1}, *a{i - 1}]\n" for i in range(1, 40)), "TOO_LARGE"),
    ("a: &a [*a]", "TOO_DEEP"),
], ids=["list", "dashes", "braces", "json", "long", "alias-bomb", "alias-loop"])  # fmt: skip
def test_hostile_files_are_refused_quickly_and_do_not_crash(text, code):
    """In its own process: PyYAML's loader would end it with a segmentation fault."""
    script = (
        "import sys; from qa_agentos.modules.api_specs.openapi import parse_openapi as p; from qa_agentos.modules.api_specs.problems import SpecInvalidError\n"
        "try: p(sys.stdin.read())\nexcept SpecInvalidError as e: print(e.problems[0].code)"
    )
    done = subprocess.run([sys.executable, "-c", script], input=text, capture_output=True, text=True, timeout=30)
    assert (done.returncode, done.stdout.strip()) == (0, code), done.stderr[-500:]


def test_yaml_values_follow_json_and_cannot_be_objects():
    found = read_document("a: 012\nb: 1_000\nc: yes\nd: 2024-01-01\ne: !!python/object/apply:os.system [id]\nf: 1:30\n200: ok\ng: '5'\nh: 1.5e3\ni: ~\nj: |\n  text\n")
    assert found == {"a": 12, "b": "1_000", "c": "yes", "d": "2024-01-01", "e": ["id"], "f": "1:30", "200": "ok", "g": "5", "h": 1500.0, "i": None, "j": "text\n"}


def test_large_description_is_read_in_reasonable_time():
    schema = {"type": "object", "properties": {f"p{i}": {"type": "string"} for i in range(40)}}
    document = spec()
    document["paths"] = {f"/r{i}/{{id}}": {"get": {
        "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
        "responses": {"200": {"description": "", "content": {"application/json": {"schema": schema}}}},
    }} for i in range(500)}  # fmt: skip
    started = time.monotonic()
    assert len(parse(document).operations) == 500 and time.monotonic() - started < 10
    document["paths"]["/one-more"] = {"get": {}}
    assert problems(document) == [("TOO_LARGE", "/paths")]


# --------------------------------------------------------------------------- API


async def member(db: AsyncSession, *scopes: str) -> Dict[str, str]:
    return await make_key(db, await make_project(db), list(scopes) or ["specs:read", "specs:write"])


async def upload(client: AsyncClient, headers: Dict[str, str], document: str = SPEC_TEXT, name: str = "Shop") -> Any:
    return await client.post("/v1/api-specs", json={"name": name, "document": document}, headers=headers)


async def test_upload_creates_versions(client: AsyncClient, db_session: AsyncSession):
    headers = await member(db_session)
    first = await upload(client, headers)
    assert first.status_code == 201, first.text
    body = first.json()
    assert (body["version"], body["title"], body["operation_count"], body["openapi_version"]) == (1, "Demo shop", 9, "3.1.0")
    assert body["security_schemes"] == ["auditor", "shopKey", "shopLogin", "staff"] and body["servers"] == ["http://127.0.0.1:8200/v1"]
    again = await upload(client, headers)
    assert (again.status_code, again.json()["id"]) == (200, body["id"])
    second = await upload(client, headers, SPEC_TEXT.replace("version: 1.0.0", "version: 1.1.0"))
    assert (second.status_code, second.json()["version"], second.json()["api_version"]) == (201, 2, "1.1.0")
    await upload(client, headers, name="Other")

    listed = (await client.get("/v1/api-specs", headers=headers)).json()
    assert [(s["name"], s["version"]) for s in listed["items"]] == [("Other", 1), ("Shop", 2)] and listed["total"] == 2
    history = (await client.get("/v1/api-specs?name=Shop&latest=false", headers=headers)).json()
    assert [s["version"] for s in history["items"]] == [2, 1]
    found = (await client.get(f"/v1/api-specs/{body['id']}", headers=headers)).json()
    assert {**found, "created_at": None} == {**body, "created_at": None}  # SQLite drops the time zone
    operations = (await client.get(f"/v1/api-specs/{body['id']}/operations", headers=headers)).json()["items"]
    assert [o["operation_id"] for o in operations][:2] == ["listProducts", "createProduct"]


async def test_broken_upload_is_a_clear_error_and_stores_nothing(client: AsyncClient, db_session: AsyncSession):
    headers = await member(db_session)
    answer = await upload(client, headers, json.dumps(spec(operation={"security": [{"nope": []}]})))
    assert answer.status_code == 422 and answer.json()["error"] == {
        "code": "API_SPEC_INVALID", "message": "The API description cannot be used",
        "details": [{"code": "SECURITY_SCHEME_MISSING", "path": "/paths/~1a/get/security/0", "message": "The login method 'nope' is not described."}],
    }  # fmt: skip
    too_long = await upload(client, headers, "MARKED" * 400_000)
    assert (too_long.status_code, too_long.json()["error"]["code"]) == (422, "REQUEST_INVALID") and "MARKED" not in too_long.text
    assert (await client.get("/v1/api-specs", headers=headers)).json()["total"] == 0


async def test_projects_and_scopes(client: AsyncClient, db_session: AsyncSession):
    headers, other = await member(db_session), await member(db_session)
    spec_id = (await upload(client, headers)).json()["id"]
    for path in ("", "/operations"):
        assert (await client.get(f"/v1/api-specs/{spec_id}{path}", headers=other)).status_code == 404
    assert (await client.get("/v1/api-specs", headers=other)).json()["total"] == 0
    assert (await client.get(f"/v1/api-specs/{uuid.uuid4()}", headers=headers)).status_code == 404
    reader = await member(db_session, "specs:read")
    assert (await upload(client, reader)).status_code == 403
    assert (await client.get("/v1/api-specs", headers=await member(db_session, "runs:read"))).status_code == 403
    assert (await client.get("/v1/api-specs")).status_code == 401
