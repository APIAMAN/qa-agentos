"""Connects the login methods of an API with the credentials of a target."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Sequence, Set, Tuple
from urllib.parse import urljoin, urlsplit

from qa_agentos.execution_contracts import CredentialKind, HttpMethod
from qa_agentos.execution_contracts.policy import canonical_origin
from qa_agentos.modules.api_specs.openapi import ApiDescription, Operation, SecurityScheme
from qa_agentos.runner.http_plan import Auth
from qa_agentos.runtime.testruns import CredentialInfo, EngineInputError, TestTarget

#: Which credentials can serve a login method.
_KINDS: Mapping[str, Tuple[CredentialKind, ...]] = {
    "api_key": (CredentialKind.API_KEY,),
    "basic": (CredentialKind.BASIC,),
    "bearer": (CredentialKind.BEARER,),
}


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return canonical_origin(f"{parts.scheme}://{parts.netloc}")


def choose_base_url(target: TestTarget, servers: Sequence[str], given: Optional[str]) -> str:
    """Where the API is on this target. Raises :class:`EngineInputError`."""
    allowed = target.policy.allowed_origins
    if given:
        url = given.rstrip("/")
        if not target.policy.allows_url(url) or any(c in url for c in "?#\\"):
            raise EngineInputError("BASE_URL_NOT_ALLOWED", f"The address {given[:200]} is not allowed by target '{target.name}'.")
        return url
    for server in servers:
        if target.policy.allows_url(server):
            return server.rstrip("/")
    if len(allowed) > 1:
        raise EngineInputError(
            "BASE_URL_REQUIRED", f"Target '{target.name}' has several addresses. Give the 'base_url' of the API."
        )
    path = urlsplit(servers[0]).path if servers else ""
    url = allowed[0] + "/" + path.strip("/") if path.strip("/") else allowed[0]
    if "{" in url or not url.isascii() or " " in url:
        raise EngineInputError("BASE_URL_REQUIRED", "The address in the API description is incomplete. Give the 'base_url' of the API.")
    return url


@dataclass
class Logins:
    #: By name of the login method, or ``method:credential`` for a chosen credential.
    auth: Dict[str, Auth] = field(default_factory=dict)
    #: Login methods without a credential.
    missing: List[str] = field(default_factory=list)
    _api: Optional[ApiDescription] = None
    _usable: Dict[str, List[CredentialInfo]] = field(default_factory=dict)
    _base_url: str = ""
    _token_url: Optional[str] = None

    def needed(self, operation: Operation) -> bool:
        """Whether the operation refuses requests without a login."""
        return bool(operation.security) and all(operation.security)

    def default(self, operation: Operation) -> Optional[Tuple[str, ...]]:
        """The login to use, ``()`` if none is needed, ``None`` if there is no credential for it."""
        if not self.needed(operation):
            return ()
        for alternative in operation.security:
            if all(need.scheme in self.auth for need in alternative):
                return tuple(need.scheme for need in alternative)
        return None

    def with_credential(self, operation: Operation, name: str) -> Optional[Tuple[str, ...]]:
        """The login with a certain credential, or ``None`` if the operation cannot use it."""
        for alternative in operation.security:
            if len(alternative) != 1:
                continue
            scheme = alternative[0].scheme
            for credential in self._usable.get(scheme, []):
                if credential.name == name and self._api is not None:
                    if scheme in self.auth and self.auth[scheme].credential == name:
                        return (scheme,)
                    key = f"{scheme}:{name}"
                    self.auth[key] = self._auth(scheme, self._api.security_schemes[scheme], credential)
                    return (key,)
        return None

    def usable_credentials(self, operation: Operation) -> List[str]:
        return sorted({c.name for needs in operation.security if len(needs) == 1 for c in self._usable.get(needs[0].scheme, [])})

    def _auth(self, name: str, scheme: SecurityScheme, credential: CredentialInfo) -> Auth:
        if scheme.kind == "api_key":
            return Auth(credential=credential.name, kind="api_key", location=scheme.location, name=scheme.name)
        if credential.kind is not CredentialKind.OAUTH2_CLIENT:
            return Auth(credential=credential.name, kind=scheme.kind)
        scopes: Set[str] = set()
        for operation in self._api.operations if self._api else []:
            scopes |= {s for needs in operation.security for need in needs if need.scheme == name for s in need.scopes}
        url = self._token_url or urljoin(self._base_url + "/", scheme.token_url or "")
        return Auth(credential=credential.name, kind="oauth2_client", token_url=url, scopes=tuple(sorted(scopes)))


def find_logins(
    api: ApiDescription, target: TestTarget, base_url: str, chosen: Mapping[str, str], token_url: Optional[str]
) -> Logins:
    """Raises :class:`EngineInputError` if it is not clear which credential to use."""
    logins = Logins(_api=api, _base_url=base_url, _token_url=token_url)
    origin = origin_of(base_url)
    used = {need.scheme for operation in api.operations for needs in operation.security for need in needs}
    if unknown := sorted(set(chosen) - set(api.security_schemes)):
        raise EngineInputError("CREDENTIAL_CHOICE_INVALID", f"The API has no login method named {', '.join(unknown)[:200]}.")
    for name in sorted(used):
        scheme = api.security_schemes[name]
        kinds = _KINDS.get(scheme.kind, ())
        if scheme.kind == "bearer" and scheme.token_url:
            kinds = (*kinds, CredentialKind.OAUTH2_CLIENT)
        usable = [c for c in target.credentials if c.kind in kinds and origin in c.origins]
        wanted = chosen.get(name)
        # Not by itself: a credential named after another login method, or a fixed token where the API
        # expects one from its token address. Sending the wrong login would look like a bug of the API.
        likely = [
            c for c in usable
            if c.name in (name, wanted) or (c.name not in api.security_schemes and (not scheme.token_url or c.kind is CredentialKind.OAUTH2_CLIENT))
        ]  # fmt: skip
        logins._usable[name] = likely
        matching = [c for c in usable if c.name == wanted] if wanted else ([c for c in likely if c.name == name] or likely)
        if wanted and not matching:
            raise EngineInputError("CREDENTIAL_CHOICE_INVALID", f"The credential '{wanted[:128]}' cannot be used for '{name[:128]}'.")
        if len(matching) > 1:
            names = ", ".join(c.name for c in matching)
            raise EngineInputError(
                "CREDENTIAL_CHOICE_REQUIRED", f"Several credentials fit the login method '{name}': {names}. Choose one in 'credentials'."
            )
        if not matching:
            logins.missing.append(name)
            continue
        logins.auth[name] = logins._auth(name, scheme, matching[0])
    return logins


def auth_problems(auth: Mapping[str, Auth], target: TestTarget, base_url: str) -> List[str]:
    """Why the logins of a plan cannot be used with this target."""
    credentials = {credential.name: credential for credential in target.credentials}
    problems: List[str] = []
    for name, login in auth.items():
        credential = credentials.get(login.credential)
        if credential is None or credential.kind.value != login.kind:
            problems.append(f"Login '{name}': the target has no {login.kind} credential named '{login.credential}'.")
            continue
        if origin_of(base_url) not in credential.origins:
            problems.append(f"Login '{name}': the credential '{login.credential}' may not be sent to {base_url}.")
        if login.token_url is not None:
            if not target.policy.allows_url(login.token_url) or origin_of(login.token_url) not in credential.origins:
                problems.append(f"Login '{name}': the token address {login.token_url[:200]} is not allowed for this target and credential.")
            elif not target.policy.allows_method(HttpMethod.POST):
                problems.append(f"Login '{name}': fetching a token needs the method POST, which the target does not allow.")
    return problems
