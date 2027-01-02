"""What an execution may reach and do."""

from __future__ import annotations

import ipaddress
import re
from enum import StrEnum
from typing import Annotated, FrozenSet, Optional, Self, Tuple
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator

from .base import StrictModel, VersionedMessage

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class HttpMethod(StrEnum):
    GET = "GET"
    HEAD = "HEAD"
    OPTIONS = "OPTIONS"
    POST = "POST"
    PUT = "PUT"
    PATCH = "PATCH"
    DELETE = "DELETE"


SAFE_METHODS: FrozenSet[HttpMethod] = frozenset({HttpMethod.GET, HttpMethod.HEAD, HttpMethod.OPTIONS})

_DEFAULT_PORTS = {"http": 80, "https": 443}
_HOST = re.compile(r"(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*", re.ASCII)
_NUMERIC_LABEL = re.compile(r"\d+|0x[0-9a-f]*", re.ASCII)
_PRIVATE_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")

# Cloud metadata services. Blocked even when private networks are allowed.
_METADATA_HOSTS = frozenset({"metadata", "metadata.google.internal", "instance-data", "instance-data.ec2.internal"})
_METADATA_ADDRESSES = frozenset(
    ipaddress.ip_address(a) for a in ("100.100.100.200", "168.63.129.16", "fd00:ec2::254", "fd20:ce::254")
)
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def _embedded_ipv4(address: IPAddress) -> Optional[IPAddress]:
    """The IPv4 address inside an IPv6 transition address, which is where the traffic would go."""
    if isinstance(address, ipaddress.IPv4Address):
        return None
    if address.ipv4_mapped or address.sixtofour:
        return address.ipv4_mapped or address.sixtofour
    if address.teredo:
        return address.teredo[1]
    return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF) if address in _NAT64 else None


def address_allowed(address: IPAddress, *, allow_private_network: bool) -> bool:
    embedded = _embedded_ipv4(address)
    if embedded is not None:
        return address_allowed(embedded, allow_private_network=allow_private_network)
    if address in _METADATA_ADDRESSES or address.is_link_local or address.is_multicast or address.is_unspecified:
        return False
    if address.is_loopback:  # IPv6 loopback also counts as reserved
        return allow_private_network
    if address.is_reserved:
        return False
    return address.is_global or allow_private_network


def _origin_and_host(url: str) -> Tuple[str, str]:
    """Canonical ``scheme://host[:port]`` and host. Ambiguous URLs are refused, not repaired."""
    if not re.fullmatch(r"[\x21-\x7e]+", url) or "\\" in url:
        raise ValueError("URL contains characters that are not allowed")
    parts = urlsplit(url)
    if parts.scheme not in _DEFAULT_PORTS:
        raise ValueError("URL must use http or https")
    if "@" in parts.netloc or parts.netloc.endswith(":"):
        raise ValueError("URL must not contain a username, password or empty port")
    host, port = (parts.hostname or "").lower(), parts.port
    if port == 0:
        raise ValueError("URL port is not valid")
    if parts.netloc.startswith("["):
        if "%" in host:
            raise ValueError("URL host is not valid")
        host = str(ipaddress.IPv6Address(host))
        shown = f"[{host}]"
    else:
        if not _HOST.fullmatch(host):
            raise ValueError("URL host is not valid")
        if _NUMERIC_LABEL.fullmatch(host.rsplit(".", 1)[-1]):
            host = str(ipaddress.IPv4Address(host))  # refuses short, octal and hex forms such as 127.1
        shown = host
    suffix = "" if port is None or port == _DEFAULT_PORTS[parts.scheme] else f":{port}"
    return f"{parts.scheme}://{shown}{suffix}", host


def canonical_origin(value: str) -> str:
    """Validate an origin and return its one canonical spelling."""
    try:
        origin, _ = _origin_and_host(value)
        rest = urlsplit(value)
    except ValueError:
        raise ValueError("origin must be http(s)://host[:port]") from None
    if rest.path not in ("", "/") or "?" in value or "#" in value:
        raise ValueError("origin must not contain a path, query or fragment")
    return origin


def _host_allowed(host: str, *, allow_private_network: bool) -> bool:
    if host in _METADATA_HOSTS:
        return False
    try:
        return address_allowed(ipaddress.ip_address(host), allow_private_network=allow_private_network)
    except ValueError:
        pass
    is_private = "." not in host or host.endswith(_PRIVATE_SUFFIXES)
    return allow_private_network or not is_private


class TargetPolicy(StrictModel, VersionedMessage):
    """Limits of one execution. Whoever connects must also check every resolved IP address with
    :meth:`allows_address`: a public host name can point to a private address."""

    allowed_origins: Annotated[Tuple[str, ...], Field(min_length=1, max_length=20)]
    allowed_methods: Annotated[Tuple[HttpMethod, ...], Field(min_length=1)] = tuple(sorted(SAFE_METHODS))
    allow_private_network: bool = False
    #: The execution may change data in the target. Requires an approval (see ``ExecutionRequest``).
    allow_state_changes: bool = False

    @field_validator("allowed_origins")
    @classmethod
    def _canonical_origins(cls, value: Tuple[str, ...]) -> Tuple[str, ...]:
        return tuple(sorted({canonical_origin(origin) for origin in value}))

    @field_validator("allowed_methods")
    @classmethod
    def _sorted_methods(cls, value: Tuple[HttpMethod, ...]) -> Tuple[HttpMethod, ...]:
        return tuple(sorted(set(value)))

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        for origin in self.allowed_origins:
            if not _host_allowed(_origin_and_host(origin)[1], allow_private_network=self.allow_private_network):
                raise ValueError("allowed_origins contains a blocked host, or a private one without allow_private_network")
        if not self.allow_state_changes and not SAFE_METHODS.issuperset(self.allowed_methods):
            raise ValueError("methods that change data need allow_state_changes")
        return self

    def allows_url(self, url: str) -> bool:
        try:
            return _origin_and_host(url)[0] in self.allowed_origins
        except ValueError:
            return False

    def allows_method(self, method: str) -> bool:
        return method in self.allowed_methods

    def allows_address(self, address: str | IPAddress) -> bool:
        """Whether a connection to this resolved IP address is allowed."""
        try:
            parsed = ipaddress.ip_address(address)
        except ValueError:
            return False
        return address_allowed(parsed, allow_private_network=self.allow_private_network)
