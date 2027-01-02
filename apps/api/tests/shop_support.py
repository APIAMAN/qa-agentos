"""The demo shop (examples/buggy-shop) for tests: server, target, credentials and a plan as a model would write it."""

from __future__ import annotations

import importlib.util
import json
import threading
import uuid
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from pydantic import SecretStr
from qa_agentos.execution_contracts import (
    ApprovalReference,
    CredentialKind,
    Engine,
    ExecutionCredential,
    ExecutionLimits,
    ExecutionRequest,
    HttpMethod,
    TargetPolicy,
    TestPlan,
    execution_payload_hash,
)
from qa_agentos.runtime.events import utc_now
from qa_agentos.runtime.testruns import CredentialInfo, TestTarget

ROOT = Path(__file__).resolve().parents[3]
SPEC_TEXT = (ROOT / "examples/buggy-shop/openapi.yaml").read_text()

_source = importlib.util.spec_from_file_location("buggy_shop", ROOT / "examples/buggy-shop/shop.py")
assert _source and _source.loader
shop = importlib.util.module_from_spec(_source)
_source.loader.exec_module(shop)

LOGINS: Dict[str, Tuple[CredentialKind, Dict[str, str]]] = {
    "shopKey": (CredentialKind.API_KEY, {"value": shop.API_KEY}),
    "auditor": (CredentialKind.BASIC, {"username": shop.USER, "password": shop.PASSWORD}),
    "staff": (CredentialKind.BEARER, {"token": shop.STAFF_TOKEN}),
    "shopLogin": (CredentialKind.OAUTH2_CLIENT, {"client_id": shop.CLIENT_ID, "client_secret": shop.CLIENT_SECRET}),
}
#: Bugs that only a sequence of requests shows.
SEQUENCE_BUGS = ["wrong-total", "delete-keeps-product", "stock-not-reduced"]


@contextmanager
def serving(*bugs: str) -> Iterator[str]:
    """The shop's origin."""
    server = shop.make_server(0, frozenset(bugs))
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def policy_for(*origins: str, methods: Tuple[HttpMethod, ...] = tuple(HttpMethod), writes: bool = True) -> TargetPolicy:
    return TargetPolicy(allowed_origins=origins, allowed_methods=methods, allow_private_network=True, allow_state_changes=writes)


def target_for(origin: str, *names: str, policy: Optional[TargetPolicy] = None) -> TestTarget:
    return TestTarget(
        target_id=uuid.uuid4(), name="Demo shop", policy=policy or policy_for(origin),
        credentials=tuple(CredentialInfo(name=n, kind=LOGINS[n][0], origins=(origin,)) for n in names or LOGINS),
    )  # fmt: skip


def credentials_for(target: TestTarget) -> Tuple[ExecutionCredential, ...]:
    return tuple(
        ExecutionCredential(
            name=c.name, kind=c.kind, origins=c.origins, expires_at=utc_now() + timedelta(minutes=5),
            values={k: SecretStr(v) for k, v in LOGINS[c.name][1].items()},
        )
        for c in target.credentials
    )  # fmt: skip


def request_for(target: TestTarget, plan: TestPlan, **limits: int) -> ExecutionRequest:
    fingerprint = execution_payload_hash(Engine.HTTP, target.target_id, plan, target.policy)
    return ExecutionRequest(
        execution_id=uuid.uuid4(), run_id=uuid.uuid4(), attempt=1, engine=Engine.HTTP, target_id=target.target_id,
        plan=plan, target_policy=target.policy, limits=ExecutionLimits(**limits), credentials=credentials_for(target),
        approval=ApprovalReference(approval_id=uuid.uuid4(), payload_hash=fingerprint) if target.policy.allow_state_changes else None,
    )  # fmt: skip


def step(operation: str, status: int, body: Any = None, *, checks: Any = (), save: Any = (), login: str = "default", **parameters: Any) -> Dict[str, Any]:
    return {
        "operation_id": operation,
        "login": login,
        "parameters": [{"name": k, "value": str(v)} for k, v in parameters.items()],
        "body_json": None if body is None else json.dumps(body),
        "expected_status": status,
        "checks": [{"path": p, "op": op, "value_json": None if op in ("exists", "absent") else json.dumps(v)} for p, op, v in checks],
        "save": [{"name": n, "path": p} for n, p in save],
    }


def sequences() -> Dict[str, List[Dict[str, Any]]]:
    """Finds ``SEQUENCE_BUGS``."""
    product = {"name": "Lamp {{unique}}", "price": 20, "stock": 5}
    create = step("createProduct", 201, product, save=[("product", "$.id")])
    remove = step("deleteProduct", 204, productId="{{product}}")
    return {
        "cases": [
            {
                "title": "An order costs price times quantity and takes the stock",
                "steps": [
                    create,
                    step("createOrder", 201, {"productId": "{{product}}", "quantity": 3}, checks=[("$.total", "equals", 60), ("$.productId", "equals", "{{product}}")]),
                    step("getProduct", 200, productId="{{product}}", checks=[("$.stock", "equals", 2)]),
                    remove,
                ],
            },
            {
                "title": "A removed product is gone",
                "steps": [create, remove, step("getProduct", 404, productId="{{product}}")],
            },
        ]
    }
