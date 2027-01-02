"""Execution contracts: serialization, validation, version compatibility and invalid input.

``fixtures/execution_contracts/v1.0`` holds real version 1.0 messages. Never edit them to make a
test pass: if one no longer parses, the change breaks deployed runners and needs a new major version.
"""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict

import pytest
import qa_agentos.execution_contracts as contracts
from pydantic import ValidationError
from qa_agentos.execution_contracts import (
    ApprovalReference,
    ContractError,
    ContractErrorCode,
    ExecutionEvent,
    ExecutionRequest,
    ExecutionResult,
    HttpMethod,
    TargetPolicy,
    execution_payload_hash,
)
from qa_agentos.execution_contracts.base import MAX_MESSAGE_BYTES
from qa_agentos.execution_contracts.request import MAX_ARTIFACT_BYTES, MAX_PLAN_BYTES

PACKAGE = Path(contracts.__file__).parent
FIXTURES = Path(__file__).parent / "fixtures" / "execution_contracts" / "v1.0"
SECRET = "example-secret-value"

MESSAGES: Dict[str, Any] = {
    "request_full.json": ExecutionRequest,
    "request_minimal.json": ExecutionRequest,
    "policy_full.json": TargetPolicy,
    "policy_minimal.json": TargetPolicy,
    "event_case_finished.json": ExecutionEvent,
    "event_minimal.json": ExecutionEvent,
    "result_full.json": ExecutionResult,
    "result_minimal.json": ExecutionResult,
}


def load(name: str) -> Dict[str, Any]:
    document: Dict[str, Any] = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return document


def parse(model: Any, document: Any) -> Any:
    return model.from_json(json.dumps(document))


def refused(model: Any, document: Any) -> ContractError:
    with pytest.raises(ContractError) as caught:
        parse(model, document)
    return caught.value


# ------------------------------------------------------------------------------------ independence


def test_package_imports_only_stdlib_pydantic_and_itself():
    allowed = sys.stdlib_module_names | {"pydantic"}
    for path in PACKAGE.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                assert {alias.name.split(".")[0] for alias in node.names} <= allowed, path.name
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 1 or (node.level == 0 and (node.module or "").split(".")[0] in allowed), path.name


def test_copied_package_works_without_the_application(tmp_path):
    shutil.copytree(PACKAGE, tmp_path / "runner_contracts", ignore=shutil.ignore_patterns("__pycache__"))
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import runner_contracts as c\n"
        "c.ExecutionRequest.from_json(open(sys.argv[2], 'rb').read())\n"
        "print([m for m in sys.modules if m.split('.')[0] in ('qa_agentos', 'sqlalchemy', 'hatchet_sdk', 'minio')])"
    )
    args = [sys.executable, "-I", "-c", code, str(tmp_path), str(FIXTURES / "request_full.json")]
    done = subprocess.run(args, capture_output=True, text=True, timeout=60)
    assert (done.returncode, done.stdout.strip()) == (0, "[]"), done.stderr


# ----------------------------------------------------------------------------------- serialization


@pytest.mark.parametrize(("name", "model"), MESSAGES.items())
def test_v1_0_message_round_trips(name, model):
    document = load(name)
    message = parse(model, document)
    again = model.from_json(message.to_json())
    assert again == message
    sent = json.loads(message.to_json())
    if name.endswith("_minimal.json"):  # nothing lost or rewritten; only defaults may be added
        assert json.loads(message.model_dump_json(exclude_unset=True)) == document
    else:
        assert sent == document
        assert set(model.model_fields) == set(document)  # the full example really covers every field


def test_secrets_are_sent_only_by_to_json():
    request = parse(ExecutionRequest, load("request_full.json"))
    assert SECRET in request.to_json()
    for text in (request.model_dump_json(), str(request.model_dump()), repr(request), str(request)):
        assert SECRET not in text


def test_masked_request_is_refused_instead_of_sending_asterisks():
    request = parse(ExecutionRequest, load("request_full.json"))
    with pytest.raises(ContractError) as caught:
        ExecutionRequest.from_json(request.model_dump_json())
    assert "masked" in caught.value.details[0]["message"]


@pytest.mark.parametrize(
    "corrupt",
    [
        lambda d: d["credentials"][0].update(kind="basic"),
        lambda d: d["credentials"][0].update(unknown=SECRET),
        lambda d: d["credentials"][0]["values"].update(token=SECRET + "\r\nX-Injected: 1"),
        lambda d: d.update(attempt=SECRET),
        lambda d: d.update(schema_version=SECRET),
    ],
)
def test_errors_never_contain_the_rejected_values(corrupt):
    document = load("request_full.json")
    corrupt(document)
    error = refused(ExecutionRequest, document)
    assert SECRET not in f"{error} {error.details}"
    assert error.__cause__ is None and error.__context__ is None


def test_broken_json_error_does_not_carry_the_message():
    with pytest.raises(ContractError) as caught:
        ExecutionRequest.from_json('{"token": "' + SECRET)
    assert caught.value.code is ContractErrorCode.INVALID_JSON
    assert caught.value.__context__ is None


def test_messages_cannot_be_changed_after_validation():
    with pytest.raises(ValidationError):
        parse(TargetPolicy, load("policy_full.json")).allow_private_network = True


# ----------------------------------------------------------------------------------- compatibility


@pytest.mark.parametrize(("name", "model"), MESSAGES.items())
@pytest.mark.parametrize("version", ["0.9", "2.0", "1", "1.0.0", "01.0", "1.0\n", "", 1.0, None])
def test_other_major_or_malformed_versions_are_refused(name, model, version):
    assert refused(model, {**load(name), "schema_version": version}).code is ContractErrorCode.UNSUPPORTED_VERSION


@pytest.mark.parametrize("model", [ExecutionRequest, TargetPolicy, ExecutionEvent, ExecutionResult])
def test_version_is_required_in_messages(model):
    assert refused(model, {}).code is ContractErrorCode.UNSUPPORTED_VERSION


@pytest.mark.parametrize(("name", "model"), [("request_full.json", ExecutionRequest), ("policy_full.json", TargetPolicy)])
def test_messages_to_the_runner_fail_closed(name, model):
    newer = refused(model, {**load(name), "schema_version": "1.1"})
    assert newer.code is ContractErrorCode.UNSUPPORTED_VERSION
    unknown = refused(model, {**load(name), "new_restriction": True})
    assert (unknown.code, unknown.details[0]["path"]) == (ContractErrorCode.INVALID_MESSAGE, "/new_restriction")


@pytest.mark.parametrize("changes", [{"new_restriction": True}, {"schema_version": "1.1"}])
def test_policy_inside_a_request_fails_closed_too(changes):
    document = load("request_minimal.json")
    document["target_policy"].update(changes)
    assert refused(ExecutionRequest, document).code is ContractErrorCode.INVALID_MESSAGE


@pytest.mark.parametrize(("name", "model"), [("event_case_finished.json", ExecutionEvent), ("result_full.json", ExecutionResult)])
def test_messages_from_a_newer_runner_are_accepted(name, model):
    document = {**load(name), "schema_version": "1.7", "added_later": {"x": 1}}
    if "cases" in document:
        document["cases"][0]["added_later"] = 1
    message = parse(model, document)
    assert message.schema_version == "1.7"
    assert "added_later" not in message.to_json()


# ----------------------------------------------------------------------------------- invalid input


@pytest.mark.parametrize(
    ("data", "code"),
    [
        ("", ContractErrorCode.INVALID_JSON),
        ("{", ContractErrorCode.INVALID_JSON),
        (b"\xff\xfe", ContractErrorCode.INVALID_JSON),
        ('"\ud800"', ContractErrorCode.INVALID_JSON),
        ("[" * 200_000, ContractErrorCode.INVALID_JSON),
        ("[]", ContractErrorCode.INVALID_MESSAGE),
        ("null", ContractErrorCode.INVALID_MESSAGE),
        (b" " * (MAX_MESSAGE_BYTES + 1), ContractErrorCode.MESSAGE_TOO_LARGE),
    ],
    ids=["empty", "cut-off", "not-utf8", "surrogate", "too-deep", "list", "null", "too-large"],
)
@pytest.mark.parametrize("model", [ExecutionRequest, ExecutionResult])
def test_unreadable_messages(model, data, code):
    with pytest.raises(ContractError) as caught:
        model.from_json(data)
    assert caught.value.code is code


def _set(path: str, value: Any) -> Callable[[Dict[str, Any]], None]:
    def change(document: Dict[str, Any]) -> None:
        *parents, last = path.split(".")
        target: Any = document
        for part in parents:
            target = target[int(part)] if isinstance(target, list) else target[part]
        target[int(last) if isinstance(target, list) else last] = value

    return change


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("execution_id", "not-a-uuid"),
        ("attempt", 0),
        ("attempt", "1"),
        ("attempt", True),
        ("engine", "ssh"),
        ("plan.case_ids", []),
        ("plan.case_ids", ["a", "a"]),
        ("plan.case_ids", ["bad id"]),
        ("plan.case_ids", ["login\n"]),
        ("plan.body", []),
        ("plan.body", {"x": float("nan")}),
        ("plan.body", {"x": "a" * MAX_PLAN_BYTES}),
        ("limits.action_timeout_ms", 45_000),  # longer than the case limit
        ("limits.job_timeout_ms", 600_001),
        ("limits.max_artifact_bytes", MAX_ARTIFACT_BYTES + 1),
        ("credentials.0.origins", ["https://other.example.com"]),
        ("credentials.0.origins", []),
        ("credentials.0.expires_at", "2030-01-01T00:00:00"),  # no time zone
        ("credentials.0.values", {}),
        ("credentials.0.values", {"token": ""}),
        ("credentials.0.values", {"token": "x", "extra": "y"}),
        ("credentials.1.name", "api-user"),  # duplicate
        ("approval", None),  # the example changes data
        ("approval.payload_hash", "0" * 64),
    ],
)
def test_invalid_requests(path, value):
    document = load("request_full.json")
    _set(path, value)(document)
    assert refused(ExecutionRequest, document).code is ContractErrorCode.INVALID_MESSAGE


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("engine", "http"),  # the example contains a repaired locator
        ("finished_at", "2020-01-01T00:00:00Z"),
        ("error", {"code": "X", "message": ""}),  # completed
        ("status", "timed_out"),  # without error
        ("cases", []),
        ("cases.0.assertions", []),  # passed without checking anything
        ("cases.0.assertions.0.passed", False),
        ("cases.0.repairs", 1),  # a hidden repair
        ("cases.0.status", "failed"),  # no failure given
        ("cases.0.failure", {"category": "timeout", "message": ""}),  # passed with a failure
        ("cases.1.repairs", 0),
        ("cases.1.case_id", "login"),  # duplicate
        ("cases.2.failure.category", "network"),  # target down is not a failed test
        ("cases.2.failure.category", "policy_block"),
        ("cases.2.assertions.0.passed", True),
        ("cases.0.duration_ms", -1),
        ("artifacts.0.name", "../trace.zip"),
        ("artifacts.0.name", "a/b.zip"),
        ("artifacts.0.name", ".hidden"),
        ("artifacts.0.name", "run.SH"),
        ("artifacts.0.name", "shot.png"),  # duplicate
        ("artifacts.0.sensitive", False),  # a trace
        ("artifacts.0.sha256", "ABC"),
        ("artifacts.0.size_bytes", MAX_ARTIFACT_BYTES + 1),
        ("artifacts.0.artifact_type", "binary"),
    ],
)
def test_invalid_results(path, value):
    document = load("result_full.json")
    _set(path, value)(document)
    assert refused(ExecutionResult, document).code is ContractErrorCode.INVALID_MESSAGE


@pytest.mark.parametrize(
    "changes",
    [
        {"case_id": None},
        {"case_status": None},
        {"type": "case_started"},  # with a status
        {"type": "heartbeat"},
        {"type": "unknown"},
        {"sequence": 0},
        {"occurred_at": "2026-12-27T10:00:00"},
        {"occurred_at": 1},
    ],
)
def test_invalid_events(changes):
    error = refused(ExecutionEvent, {**load("event_case_finished.json"), **changes})
    assert error.code is ContractErrorCode.INVALID_MESSAGE


# ------------------------------------------------------------------------------------------ policy


def policy(*origins: str, **fields: Any) -> TargetPolicy:
    return TargetPolicy(allowed_origins=origins, **fields)


def test_policy_is_safe_by_default():
    default = policy("https://shop.example.com")
    assert set(default.allowed_methods) == {HttpMethod.GET, HttpMethod.HEAD, HttpMethod.OPTIONS}
    assert not default.allow_private_network and not default.allow_state_changes
    assert not default.allows_method("POST")
    with pytest.raises(ValidationError, match="allow_state_changes"):
        policy("https://shop.example.com", allowed_methods=(HttpMethod.DELETE,))


def test_origins_have_one_spelling():
    mixed = policy("HTTPS://Shop.Example.com:443/", "https://shop.example.com", "http://[2606:4700:0::1]:8080")
    assert mixed.allowed_origins == ("http://[2606:4700::1]:8080", "https://shop.example.com")


@pytest.mark.parametrize(
    "origin",
    [
        "shop.example.com", "ftp://shop.example.com", "https://", "https://*.example.com", "https://shop.example.com/api",
        "https://shop.example.com?", "https://shop.example.com#", "https://user@shop.example.com", "https://a:b@example.com",
        "https://shop.example.com:0", "https://shop.example.com:99999", "https://shop.example.com:", " https://example.com",
        "https://exam\tple.com", "https://example.com\\@evil.com", "https://bücher.example", "https://example.com.",
        "https://127.1", "https://2130706433", "https://0x7f000001", "https://0177.0.0.1", "https://[fe80::1%25eth0]",
    ],
)  # fmt: skip
@pytest.mark.parametrize("allow_private_network", [False, True])
def test_invalid_origins(origin, allow_private_network):
    with pytest.raises(ValidationError):
        policy(origin, allow_private_network=allow_private_network)


PRIVATE = ["localhost", "app.localhost", "postgres", "db.internal", "127.0.0.1", "10.0.0.5", "192.168.1.1", "[::1]", "[fd12::1]"]
ALWAYS_BLOCKED = ["169.254.169.254", "metadata.google.internal", "100.100.100.200", "[fd00:ec2::254]", "0.0.0.0", "[::ffff:169.254.169.254]"]


@pytest.mark.parametrize("host", PRIVATE)
def test_private_hosts_need_an_explicit_setting(host):
    with pytest.raises(ValidationError, match="allow_private_network"):
        policy(f"http://{host}")
    assert policy(f"http://{host}", allow_private_network=True).allows_url(f"http://{host}/x?y=1")


@pytest.mark.parametrize("host", ALWAYS_BLOCKED)
def test_metadata_hosts_are_always_blocked(host):
    with pytest.raises(ValidationError, match="blocked host"):
        policy(f"http://{host}", allow_private_network=True)


@pytest.mark.parametrize(
    ("address", "public", "private_allowed"),
    [
        ("93.184.216.34", True, True), ("2606:4700::1", True, True),
        ("10.0.0.1", False, True), ("172.17.0.1", False, True), ("127.0.0.1", False, True), ("::1", False, True),
        ("100.64.0.1", False, True), ("::ffff:10.0.0.1", False, True), ("64:ff9b::a00:1", False, True),
        ("2002:7f00:1::", False, True), ("::ffff:93.184.216.34", True, True),
        ("169.254.169.254", False, False), ("fe80::1", False, False), ("::ffff:169.254.169.254", False, False),
        ("64:ff9b::a9fe:a9fe", False, False), ("168.63.129.16", False, False), ("224.0.0.1", False, False),
        ("0.0.0.0", False, False), ("::", False, False), ("255.255.255.255", False, False), ("not-an-ip", False, False),
    ],
)  # fmt: skip
def test_resolved_addresses(address, public, private_allowed):
    assert policy("https://example.com").allows_address(address) is public
    assert policy("https://example.com", allow_private_network=True).allows_address(address) is private_allowed


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://shop.example.com/a?next=http://evil.com", True),
        ("https://SHOP.example.com:443/", True),
        ("http://shop.example.com/", False),
        ("https://shop.example.com:8443/", False),
        ("https://shop.example.com.evil.com/", False),
        ("https://shop.example.com@evil.com/", False),
        ("https://evil.com\\@shop.example.com/", False),
        ("https://evil.com#@shop.example.com/", False),
        ("//shop.example.com/", False),
        ("javascript:alert(1)", False),
        ("https://[broken/", False),
    ],
)
def test_allows_url(url, allowed):
    assert policy("https://shop.example.com").allows_url(url) is allowed


# ---------------------------------------------------------------------- approval and result matching


def test_approval_covers_plan_target_policy_and_engine():
    request = parse(ExecutionRequest, load("request_full.json"))
    parts = {"engine": request.engine, "target_id": request.target_id, "plan": request.plan, "policy": request.target_policy}
    approved = execution_payload_hash(**parts)
    assert request.approval == ApprovalReference(approval_id=request.approval.approval_id, payload_hash=approved)
    others = {
        "engine": contracts.Engine.HTTP,
        "target_id": uuid.uuid4(),
        "plan": request.plan.model_copy(update={"body": {**request.plan.body, "steps": []}}),
        "policy": policy("https://shop.example.com"),
    }
    hashes = {approved} | {execution_payload_hash(**{**parts, key: value}) for key, value in others.items()}
    assert len(hashes) == 5


def test_credential_changes_do_not_need_a_new_approval():
    document = load("request_full.json")
    document["credentials"][0]["values"]["token"] = "rotated"
    parse(ExecutionRequest, document)


def test_result_matches_its_request():
    parse(ExecutionResult, load("result_full.json")).check_against(parse(ExecutionRequest, load("request_full.json")))


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda d: d.update(attempt=9), "attempt"),
        (lambda d: d.update(execution_id=str(uuid.uuid4())), "execution_id"),
        (lambda d: d["cases"].pop(2), "every planned case"),
        (lambda d: d["cases"][0].update(case_id="invented"), "not in the plan"),
        (lambda d: d["artifacts"][0].update(case_id="invented"), "artifact belongs"),
        (lambda d: d["artifacts"][0].update(size_bytes=20 * 1024 * 1024), "max_artifact_bytes"),
        (lambda d: [a.update(size_bytes=9 * 1024 * 1024) for a in d["artifacts"]], "max_total_artifact_bytes"),
    ],
)
def test_result_that_does_not_answer_the_request(change, problem):
    document = load("result_full.json")
    change(document)
    result = parse(ExecutionResult, document)
    with pytest.raises(ContractError, match=problem) as caught:
        result.check_against(parse(ExecutionRequest, load("request_full.json")))
    assert caught.value.code is ContractErrorCode.RESULT_MISMATCH


def test_interrupted_execution_may_report_only_some_cases():
    document = load("result_full.json")
    document.update(status="timed_out", error={"code": "JOB_TIMEOUT", "message": "Job limit reached"})
    document["cases"] = document["cases"][:1]
    parse(ExecutionResult, document).check_against(parse(ExecutionRequest, load("request_full.json")))


def test_objects_built_in_code_are_validated():
    now = datetime.now(timezone.utc)
    fields: Dict[str, Any] = {"execution_id": uuid.uuid4(), "attempt": 1, "engine": contracts.Engine.HTTP}
    error = contracts.ExecutionError(code="RUNNER_CRASHED", message="")
    failed = {"status": contracts.ExecutionStatus.FAILED, "error": error}
    assert ExecutionResult(**fields, **failed, started_at=now, finished_at=now).cases == ()
    with pytest.raises(ValidationError):
        ExecutionResult(**fields, **failed, started_at=now, finished_at=now - timedelta(seconds=1))


# ------------------------------------------------------------------- agreement with the application


def test_limits_and_names_agree_with_the_artifact_store():
    from qa_agentos.runtime import storage

    assert MAX_ARTIFACT_BYTES == storage.MAX_ARTIFACT_SIZE_BYTES
    for artifact in parse(ExecutionResult, load("result_full.json")).artifacts:
        assert storage.sanitize_filename(artifact.name) == artifact.name
