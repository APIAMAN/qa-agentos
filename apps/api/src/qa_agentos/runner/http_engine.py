"""Runs the API tests of an ``HttpPlan`` (see http_plan.py), one request after the other.

A case stops at its first step that does not go as expected. Everything it reports is cleaned of
credentials here: the worker does the same again, but it does not know tokens that were fetched meanwhile.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import quote, quote_plus, urlencode, urlsplit

from qa_agentos.execution_contracts import (
    ArtifactType,
    AssertionResult,
    CaseFailure,
    CaseResult,
    CaseStatus,
    ExecutionCredential,
    ExecutionRequest,
    FailureCategory,
)
from qa_agentos.execution_contracts.policy import SAFE_METHODS, canonical_origin
from qa_agentos.runner.engine import Report
from qa_agentos.runner.files import JobFiles
from qa_agentos.runner.http_checks import (
    NotJsonError,
    check_against_description,
    find,
    is_found,
    read_json,
    run_check,
    status_matches,
)
from qa_agentos.runner.http_plan import UNIQUE, Auth, Body, Case, HttpPlan, Step, as_text, fill, split_placeholders
from qa_agentos.runner.redaction import Redactor
from qa_agentos.runner.target import RequestFailed, TargetClient, TargetResponse

FORM = "application/x-www-form-urlencoded"
MADE_UP = "not-a-valid-credential"
HIDDEN = "[HIDDEN]"
_MAX_BODY_SHOWN = 20_000
_SENSITIVE_NAME = re.compile(r"passw|pwd|secret|token|api[-_]?key|authori[sz]ation|cookie|credential|session", re.IGNORECASE)


@dataclass
class _Token:
    value: str
    valid_until: float


@dataclass
class _Outcome:
    """What is known about a case so far."""

    assertions: List[AssertionResult] = field(default_factory=list)
    exchanges: List[Dict[str, Any]] = field(default_factory=list)
    retries: int = 0


@dataclass(frozen=True)
class _Prepared:
    url: str
    headers: Dict[str, str]
    content: Optional[bytes]
    shown: Dict[str, Any]


async def run_http(request: ExecutionRequest, client: TargetClient, report: Report, files: JobFiles) -> None:
    plan = HttpPlan.model_validate(request.plan.body)
    if tuple(case.id for case in plan.cases) != request.plan.case_ids:
        raise ValueError("the plan's cases differ from case_ids")
    job = _Job(request, plan, client, files)
    for number, case in enumerate(plan.cases, 1):
        report(await job.run(number, case))


class _Job:
    def __init__(self, request: ExecutionRequest, plan: HttpPlan, client: TargetClient, files: JobFiles) -> None:
        self._request = request
        self._plan = plan
        self._client = client
        self._files = files
        self._credentials = {credential.name: credential for credential in request.credentials}
        self._tokens: Dict[str, _Token] = {}
        self._redactor = Redactor(request.credentials)

    async def run(self, number: int, case: Case) -> CaseResult:
        started = time.monotonic()
        outcome = _Outcome()
        try:
            async with asyncio.timeout(self._request.limits.case_timeout_ms / 1000):
                status, failure = await self._steps(case, outcome)
        except TimeoutError:
            status = CaseStatus.ERROR
            failure = CaseFailure(category=FailureCategory.TIMEOUT, message="The test case took too long.")
        except Exception as exc:  # one odd case must not end the others; the text could hold a secret
            status = CaseStatus.ERROR
            failure = CaseFailure(category=FailureCategory.INTERNAL, message=f"The test could not be run ({type(exc).__name__}).")
        if failure is not None:
            self._keep_evidence(number, case, outcome, failure)
        return CaseResult(
            case_id=case.id,
            status=status,
            duration_ms=int((time.monotonic() - started) * 1000),
            assertions=tuple(outcome.assertions),
            failure=failure,
            retries=outcome.retries,
        )

    async def _steps(self, case: Case, outcome: _Outcome) -> Tuple[CaseStatus, Optional[CaseFailure]]:
        digest = hashlib.sha256(f"{self._request.execution_id}/{case.id}".encode()).hexdigest()
        variables: Dict[str, Any] = {UNIQUE: digest[:12]}
        for number, step in enumerate(case.steps, 1):
            place = f"Step {number}, {step.method} {step.path}" if len(case.steps) > 1 else f"{step.method} {step.path}"
            exchange: Dict[str, Any] = {}
            outcome.exchanges.append(exchange)
            try:
                prepared = await self._prepare(step, variables)
                exchange["request"] = prepared.shown
                response = await self._send(step, prepared, outcome)
            except RequestFailed as exc:
                exchange["error"] = exc.failure.message
                return CaseStatus.ERROR, self._failure(exc.failure.category, f"{place}: {exc.failure.message}")
            exchange["response"] = self._shown_response(response)
            if response.status == 429 and not any(status_matches(429, s) for s in step.status):
                return CaseStatus.ERROR, self._failure(
                    FailureCategory.NETWORK, f"{place}: the target limits the number of requests (status 429)."
                )
            problem = self._judge(number, step, response, variables, outcome)
            if problem:
                refused = bool(step.auth) and not step.invalid_auth and response.status in (401, 403)
                refused = refused and not any(status_matches(response.status, s) for s in step.status)
                category = FailureCategory.AUTHENTICATION if refused else FailureCategory.ASSERTION
                return CaseStatus.FAILED, self._failure(category, f"{place}: {problem}")
        return CaseStatus.PASSED, None

    def _failure(self, category: FailureCategory, message: str) -> CaseFailure:
        return CaseFailure(category=category, message=self._message(message))

    def _message(self, text: str) -> str:
        """Cleaned, and without characters that cannot be sent or stored: they may come from the target."""
        text = self._redactor.clean(text).replace("\0", "\ufffd")
        return text.encode("utf-8", "replace").decode()[:2000]

    # ----------------------------------------------------------------- the request

    async def _prepare(self, step: Step, variables: Mapping[str, Any]) -> _Prepared:
        path = "".join(
            quote(as_text(fill(piece, variables)), safe="") if is_variable else piece
            for piece, is_variable in split_placeholders(step.path)
        )
        if any(part.replace("%2e", ".").replace("%2E", ".") in (".", "..") for part in path.split("/")):
            raise RequestFailed(FailureCategory.INTERNAL, "A value would change the path of the request.")
        base = self._plan.base_url.rstrip("/")
        query = [(name, as_text(fill(value, variables))) for name, value in step.query]
        headers = {"Accept": "application/json, */*;q=0.5", "User-Agent": "qa-agentos"}
        headers |= {name: as_text(fill(value, variables)) for name, value in step.headers.items()}
        content: Optional[bytes] = None
        body: Any = None
        if step.body is not None:
            body = fill(step.body.value, variables)
            content = _encode(step.body, body)
            headers["Content-Type"] = step.body.content_type
        shown = {
            "method": step.method.value,
            "url": self._shown_url(base + path, query),
            "headers": self._shown_headers(headers),
            **({} if step.body is None else {"body": self._shown_json(body)}),
        }
        for name in step.auth:
            auth = self._plan.auth[name]
            await self._log_in(auth, base + path, query, headers, invalid=step.invalid_auth)
        if step.auth:
            shown["login"] = "made-up credentials" if step.invalid_auth else ", ".join(step.auth)
        for name, value in headers.items():
            if not (value.isascii() and value.isprintable()):
                raise RequestFailed(FailureCategory.INTERNAL, f"The value of the header {name} cannot be sent.")
        url = base + path + ("?" + urlencode(query, quote_via=quote) if query else "")
        if len(url) > 16_000:
            raise RequestFailed(FailureCategory.INTERNAL, "The address of the request is too long.")
        return _Prepared(url, headers, content, shown)

    async def _send(self, step: Step, prepared: _Prepared, outcome: _Outcome) -> TargetResponse:
        """Only requests that change nothing are tried again, and only if the connection failed."""
        for last in (False, True):
            try:
                return await self._client.send(step.method, prepared.url, headers=prepared.headers, content=prepared.content)
            except RequestFailed as exc:
                if last or exc.failure.category is not FailureCategory.NETWORK or step.method not in SAFE_METHODS:
                    raise
                outcome.retries += 1
        raise AssertionError("unreachable")

    # ----------------------------------------------------------------- login

    async def _log_in(
        self, auth: Auth, url: str, query: List[Tuple[str, str]], headers: Dict[str, str], *, invalid: bool
    ) -> None:
        if invalid:
            values = {"value": MADE_UP, "token": MADE_UP, "username": MADE_UP, "password": MADE_UP}
        elif auth.kind == "oauth2_client":
            self._credential(auth, url)
            values = {"token": await self._token(auth)}
        else:
            values = {name: secret.get_secret_value() for name, secret in self._credential(auth, url).values.items()}
        if auth.kind == "basic":
            pair = f"{values['username']}:{values['password']}".encode()
            headers["Authorization"] = f"Basic {base64.b64encode(pair).decode()}"
        elif auth.kind != "api_key":
            headers["Authorization"] = f"Bearer {values['token']}"
        elif auth.location == "header":
            headers[auth.name or ""] = values["value"]
        elif auth.location == "query":
            query.append((auth.name or "", values["value"]))
        else:
            cookie = f"{auth.name}={quote(values['value'])}"
            headers["Cookie"] = f"{headers['Cookie']}; {cookie}" if "Cookie" in headers else cookie

    def _credential(self, auth: Auth, url: str) -> ExecutionCredential:
        """The credential, if it may be used for this address."""
        credential = self._credentials.get(auth.credential)
        if credential is None or credential.kind.value != auth.kind:
            raise RequestFailed(FailureCategory.AUTHENTICATION, f"The credential '{auth.credential}' is not available.")
        if credential.expires_at <= datetime.now(timezone.utc):
            raise RequestFailed(FailureCategory.AUTHENTICATION, f"The credential '{auth.credential}' has expired.")
        parts = urlsplit(url)
        if canonical_origin(f"{parts.scheme}://{parts.netloc}") not in credential.origins:
            raise RequestFailed(
                FailureCategory.POLICY_BLOCK, f"The credential '{auth.credential}' may not be sent to this address."
            )
        return credential

    async def _token(self, auth: Auth) -> str:
        key = json.dumps([auth.credential, auth.token_url, auth.scopes])
        known = self._tokens.get(key)
        if known is not None and known.valid_until > time.monotonic():
            return known.value
        url = auth.token_url or ""
        values = {name: secret.get_secret_value() for name, secret in self._credential(auth, url).values.items()}
        form = {"grant_type": "client_credentials", **({"scope": " ".join(auth.scopes)} if auth.scopes else {})}
        pair = f"{quote_plus(values['client_id'])}:{quote_plus(values['client_secret'])}".encode()
        headers = {"Content-Type": FORM, "Accept": "application/json"}
        response = await self._client.send(
            "POST", url, content=urlencode(form).encode(),
            headers={**headers, "Authorization": f"Basic {base64.b64encode(pair).decode()}"},
        )  # fmt: skip
        if response.status in (400, 401):  # some servers want them in the body instead
            response = await self._client.send("POST", url, headers=headers, content=urlencode({**form, **values}).encode())
        if response.status != 200:
            raise RequestFailed(FailureCategory.AUTHENTICATION, f"The token address answered with status {response.status}.")
        try:
            data = read_json(response.body)
        except NotJsonError:
            data = None
        token = data.get("access_token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not 0 < len(token) <= 8192 or not (token.isascii() and token.isprintable()):
            raise RequestFailed(FailureCategory.AUTHENTICATION, "The token address returned no usable access token.")
        self._redactor.add(token)
        lifetime = data.get("expires_in")
        seconds = lifetime - 10 if isinstance(lifetime, (int, float)) and not isinstance(lifetime, bool) else 60
        self._tokens[key] = _Token(token, time.monotonic() + seconds)
        return token

    # ----------------------------------------------------------------- the response

    def _judge(
        self, number: int, step: Step, response: TargetResponse, variables: Dict[str, Any], outcome: _Outcome
    ) -> Optional[str]:
        """Record every check of the step. Returns what went wrong first."""
        first: Optional[str] = None

        def record(name: str, passed: bool, message: str) -> None:
            nonlocal first
            shown = "" if passed else self._message(message)
            outcome.assertions.append(AssertionResult(assertion_id=f"s{number}.{name}", passed=passed, message=shown))
            if not passed and first is None:
                first = message

        expected = " or ".join(step.status)
        ok = any(status_matches(response.status, status) for status in step.status)
        record("status", ok, f"expected status {expected}, but got {response.status}")
        if not ok:
            return first  # the other checks are about the expected response
        described = check_against_description(
            self._plan.operations[step.operation], self._plan.schemas, response.status, response.body,
            has_body=step.method.value != "HEAD",
        )  # fmt: skip
        if described is not None:
            record("description", described[0], f"the response does not match the API description: {described[1]}")
        for index, check in enumerate(step.checks, 1):
            expected_value = fill(check.value, variables)
            passed, message = run_check(check, expected_value, response.headers, response.body)
            if _SENSITIVE_NAME.search(check.path):
                message = f"{check.path} is not as expected"
            record(f"check{index}", passed, message)
        if step.max_duration_ms is not None:
            slow = f"the answer took {response.duration_ms} ms, allowed are {step.max_duration_ms} ms"
            record("duration", response.duration_ms <= step.max_duration_ms, slow)
        for name, path in step.save.items():
            try:
                value = find(read_json(response.body), path)
            except NotJsonError as exc:
                record(f"save.{name}", False, str(exc))
                continue
            usable = is_found(value) and isinstance(value, (str, int, float))
            if usable:
                variables[name] = value
            record(f"save.{name}", usable, f"{path} has no value that the next steps could use")
        return first

    # ----------------------------------------------------------------- evidence

    def _keep_evidence(self, number: int, case: Case, outcome: _Outcome, failure: CaseFailure) -> None:
        document = {"case": case.id, "title": case.title, "failure": failure.message, "steps": outcome.exchanges}
        text = self._redactor.clean(json.dumps(document, indent=2, ensure_ascii=False))
        # Sensitive: the target may put anything into its answers.
        self._files.add(
            f"case-{number:03d}-requests.json", ArtifactType.JSON, "application/json", text.encode("utf-8", "replace"),
            case_id=case.id, sensitive=True,
        )  # fmt: skip

    def _shown_url(self, url: str, query: List[Tuple[str, str]]) -> str:
        shown = [(name, HIDDEN if _SENSITIVE_NAME.search(name) else value) for name, value in query]
        return url + ("?" + urlencode(shown, quote_via=quote) if shown else "")

    def _shown_headers(self, headers: Mapping[str, str]) -> Dict[str, str]:
        keys = {auth.name.lower() for auth in self._plan.auth.values() if auth.name}
        return {k: HIDDEN if k.lower() in keys or _SENSITIVE_NAME.search(k) else v for k, v in headers.items()}

    def _shown_json(self, value: Any) -> Any:
        if len(json.dumps(value)) <= _MAX_BODY_SHOWN:
            return _hide(value)
        return self._cut(json.dumps(_hide(value), ensure_ascii=False))

    def _cut(self, text: str) -> str:
        """Cleaned before it is cut: half a password would no longer be recognized."""
        text = self._redactor.clean(text)
        return text if len(text) <= _MAX_BODY_SHOWN else text[:_MAX_BODY_SHOWN] + "… (cut)"

    def _shown_response(self, response: TargetResponse) -> Dict[str, Any]:
        try:
            body: Any = self._shown_json(read_json(response.body))
        except NotJsonError:
            body = self._cut(response.body.decode("utf-8", "replace"))
        return {
            "status": response.status,
            "duration_ms": response.duration_ms,
            "headers": self._shown_headers(dict(response.headers)),
            "body": body,
        }


def _hide(value: Any) -> Any:
    """Without values whose name says that they are secret."""
    if isinstance(value, dict):
        return {
            key: HIDDEN if _SENSITIVE_NAME.search(key) and isinstance(item, (str, int, float, list)) else _hide(item)
            for key, item in value.items()
        }
    return [_hide(item) for item in value] if isinstance(value, list) else value


def _encode(body: Body, value: Any) -> bytes:
    if body.content_type != FORM:
        return json.dumps(value, ensure_ascii=False).encode("utf-8", "replace")
    fields = value if isinstance(value, dict) else {}
    pairs = [(k, as_text(i)) for k, v in fields.items() for i in (v if isinstance(v, list) else [v])]
    return urlencode(pairs).encode()
