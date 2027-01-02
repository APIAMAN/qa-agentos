"""The HTTP client of the runner's engines: everything goes through the egress proxy.

The proxy is the real barrier. For HTTPS it cannot see the method, so this client checks the address and
method of every request, redirects included.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from types import TracebackType
from typing import Mapping, Optional, Self
from urllib.parse import quote, urlsplit

import httpx
from pydantic import SecretStr

from qa_agentos.execution_contracts import CaseFailure, ExecutionRequest, FailureCategory

_EGRESS_HEADER = "x-egress-code"
_REFUSED = frozenset({"ADDRESS_NOT_ALLOWED", "METHOD_NOT_ALLOWED", "IP_ADDRESS_BLOCKED", "PRIVATE_TARGETS_DISABLED"})
_UNREACHABLE = frozenset({"NAME_NOT_RESOLVED", "TARGET_UNREACHABLE", "INVALID_HTTP"})


class RequestFailed(Exception):
    """No usable answer from the target. Says why without repeating the request, which may hold a secret."""

    def __init__(self, category: FailureCategory, message: str) -> None:
        super().__init__(message)
        self.failure = CaseFailure(category=category, message=message)


@dataclass(frozen=True)
class TargetResponse:
    status: int
    headers: httpx.Headers
    body: bytes
    duration_ms: int


class TargetClient:
    def __init__(self, request: ExecutionRequest, proxy_url: str, egress_pass: SecretStr) -> None:
        self._policy = request.target_policy
        self._limits = request.limits
        proxy = urlsplit(proxy_url)
        self._client = httpx.AsyncClient(
            proxy=f"{proxy.scheme}://pass:{quote(egress_pass.get_secret_value())}@{proxy.netloc}",
            timeout=request.limits.action_timeout_ms / 1000,
            trust_env=False,
            event_hooks={"request": [self._check]},
        )

    async def __aenter__(self) -> Self:
        await self._client.__aenter__()
        return self

    async def __aexit__(
        self, kind: Optional[type[BaseException]], error: Optional[BaseException], trace: Optional[TracebackType]
    ) -> None:
        await self._client.__aexit__(kind, error, trace)

    async def _check(self, request: httpx.Request) -> None:
        if not self._policy.allows_url(str(request.url)):
            raise RequestFailed(FailureCategory.POLICY_BLOCK, "The address is not allowed by the target.")
        if not self._policy.allows_method(request.method):
            raise RequestFailed(
                FailureCategory.POLICY_BLOCK, f"The method {request.method[:20]} is not allowed by the target."
            )

    async def send(
        self, method: str, url: str, *, headers: Optional[Mapping[str, str]] = None, content: Optional[bytes] = None
    ) -> TargetResponse:
        """One request. Redirects are returned, not followed. Raises :class:`RequestFailed`."""
        started = time.monotonic()
        limit = self._limits.max_response_bytes
        body = bytearray()
        try:
            async with self._client.stream(method, url, headers=headers, content=content) as response:
                if code := response.headers.get(_EGRESS_HEADER):
                    raise _egress_failure(code)
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > limit:
                        raise RequestFailed(FailureCategory.POLICY_BLOCK, f"The response is larger than {limit} bytes.")
        except httpx.ProxyError as exc:
            found = re.search(r"[A-Z_]{5,}$", str(exc))
            raise _egress_failure(found[0] if found else "") from None
        except httpx.TimeoutException:
            raise RequestFailed(FailureCategory.TIMEOUT, "The target did not answer in time.") from None
        except httpx.HTTPError as exc:
            raise RequestFailed(FailureCategory.NETWORK, f"The request failed ({type(exc).__name__}).") from None
        return TargetResponse(
            response.status_code, response.headers, bytes(body), int((time.monotonic() - started) * 1000)
        )


def _egress_failure(code: str) -> RequestFailed:
    if code in _REFUSED:
        return RequestFailed(FailureCategory.POLICY_BLOCK, f"The egress proxy refused the connection ({code}).")
    if code in _UNREACHABLE:
        return RequestFailed(FailureCategory.NETWORK, f"The target could not be reached ({code}).")
    return RequestFailed(FailureCategory.INTERNAL, "The egress proxy did not accept the request.")
