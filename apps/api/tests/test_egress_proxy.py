"""Egress proxy: what it lets through, what it refuses, and that it cannot be tricked.

Real sockets on localhost. A fake resolver gives names any address, so public names can point anywhere.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import subprocess
import sys
import tomllib
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional
from urllib.parse import quote

import httpx
import pytest
import qa_agentos.egress.proxy as proxy_module
import yaml
from pydantic import SecretStr
from qa_agentos.egress.passes import EgressPassError, PassSigner
from qa_agentos.egress.proxy import EgressProxy
from qa_agentos.execution_contracts import HttpMethod, TargetPolicy

ROOT = Path(__file__).resolve().parents[3]
KEY = SecretStr("k" * 32)
SIGNER = PassSigner(KEY)
RUN = uuid.uuid4()


def soon(seconds: float = 60) -> datetime:
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)


def grant(*origins: str, private: bool = True, seconds: float = 60, **policy: Any) -> str:
    rules = TargetPolicy(allowed_origins=origins, allow_private_network=private, **policy)
    return SIGNER.issue(RUN, rules, soon(seconds)).get_secret_value()


class Target:
    """Answers every connection with ``reply`` and remembers what it received."""

    def __init__(self, reply: bytes, hang: bool = False) -> None:
        self.reply, self.hang = reply, hang
        self.received: List[bytes] = []
        self.ended = asyncio.Event()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.received.append(await reader.read(65536))
        if self.hang:
            await reader.read()
        else:
            writer.write(self.reply)
            await writer.drain()
        writer.close()
        self.ended.set()


class Setup:
    def __init__(self, proxy_port: int, target: Target, port: int, names: Dict[str, List[str]]) -> None:
        self.proxy_port, self.target, self.port, self.names = proxy_port, target, port, names

    def client(self, token: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(proxy=f"http://pass:{quote(token)}@127.0.0.1:{self.proxy_port}", timeout=10, trust_env=False)

    async def raw(self, data: bytes, token: Optional[str] = None, wait: float = 10) -> bytes:
        if token is not None:
            value = base64.b64encode(f"pass:{token}".encode())
            line, _, rest = data.partition(b"\r\n")
            data = line + b"\r\nProxy-Authorization: Basic " + value + b"\r\n" + rest
        reader, writer = await asyncio.open_connection("127.0.0.1", self.proxy_port)
        writer.write(data)
        try:
            return await asyncio.wait_for(reader.read(), wait)
        finally:
            writer.close()


OK = b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nX-Reply: yes\r\n\r\nhello"


@asynccontextmanager
async def running(reply: bytes = OK, *, allow_private: bool = True, hang: bool = False) -> AsyncIterator[Setup]:
    names: Dict[str, List[str]] = {"127.0.0.1": ["127.0.0.1"], "shop.example.com": ["127.0.0.1"]}

    async def resolver(host: str, port: int) -> List[str]:
        if host not in names:
            raise OSError("unknown name")
        return names[host]

    target = Target(reply, hang)
    upstream = await asyncio.start_server(target.handle, "127.0.0.1", 0)
    server = await EgressProxy(SIGNER, allow_private=allow_private, resolver=resolver).start("127.0.0.1", 0)
    async with upstream, server:
        yield Setup(server.sockets[0].getsockname()[1], target, upstream.sockets[0].getsockname()[1], names)


def code_of(answer: bytes) -> str:
    return str(json.loads(answer.partition(b"\r\n\r\n")[2])["code"])


# --------------------------------------------------------------------------- allowed traffic


async def test_plain_http_is_forwarded_without_proxy_headers(capsys):
    async with running() as s:
        origin = f"http://shop.example.com:{s.port}"
        async with s.client(grant(origin, allow_state_changes=True, allowed_methods=tuple(HttpMethod))) as client:
            response = await client.post(f"{origin}/users?q=MARKED", content=b"body", headers={"X-Mine": "1", "Cookie": "MARKED"})
        assert (response.status_code, response.text, response.headers["x-reply"]) == (200, "hello", "yes")
        head, _, body = s.target.received[0].partition(b"\r\n\r\n")
    assert head.startswith(b"POST /users?q=MARKED HTTP/1.1\r\nHost: shop.example.com:") and body == b"body"
    assert b"x-mine: 1" in head.lower() and b"proxy" not in head.lower()
    shown = capsys.readouterr().out
    assert json.loads(shown.splitlines()[-1])["event"] == "allowed" and str(RUN) in shown and "MARKED" not in shown


async def test_https_is_tunnelled_untouched():
    async with running(b"\x00server bytes\xff") as s:
        answer = await s.raw(
            f"CONNECT shop.example.com:{s.port} HTTP/1.1\r\nHost: x\r\n\r\nearly".encode(), grant(f"https://shop.example.com:{s.port}")
        )
        assert answer == b"HTTP/1.1 200 Connection Established\r\n\r\n\x00server bytes\xff"
        assert s.target.received == [b"early"]


@pytest.mark.parametrize("reply,expected", [
    (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n0\r\n\r\n", b"abc"),
    (b"HTTP/1.0 200 OK\r\n\r\nuntil close", b"until close"),
    (b"HTTP/1.1 103 Early Hints\r\nLink: x\r\n\r\n" + OK, b"hello"),
    (b"HTTP/1.1 204 No Content\r\n\r\n", b""),
])  # fmt: skip
async def test_response_framing(reply, expected):
    async with running(reply) as s:
        origin = f"http://shop.example.com:{s.port}"
        async with s.client(grant(origin)) as client:
            assert (await client.get(origin)).content == expected


async def test_large_bodies_in_both_directions():
    size = 3_000_000
    async with running() as s:
        async def echo_size(reader, writer):
            head = await reader.readuntil(b"\r\n\r\n")
            assert b"transfer-encoding: chunked" in head.lower()
            total = 0
            while line := int((await reader.readline()).strip(), 16):
                total += len(await reader.readexactly(line))
                await reader.readexactly(2)
            writer.write(f"HTTP/1.1 200 OK\r\nContent-Length: {size}\r\nX-Got: {total}\r\n\r\n".encode() + b"y" * size)
            await writer.drain()
            writer.close()

        async def chunks():
            for _ in range(30):
                yield b"x" * (size // 30)

        s.target.handle = echo_size  # type: ignore[method-assign]
        async with await asyncio.start_server(echo_size, "127.0.0.1", 0) as server:
            origin = f"http://shop.example.com:{server.sockets[0].getsockname()[1]}"
            async with s.client(grant(origin, allow_state_changes=True, allowed_methods=(HttpMethod.POST,))) as client:
                response = await client.post(origin, content=chunks())
    assert response.headers["x-got"] == str(size) and len(response.content) == size


# --------------------------------------------------------------------------- refused traffic


@pytest.mark.parametrize("address", [
    "169.254.169.254", "10.0.0.5", "127.0.0.1", "192.168.1.1", "0.0.0.0", "100.100.100.200", "::1", "::ffff:10.0.0.5",
    "fd00:ec2::254", "fe80::1%eth0", "64:ff9b::a00:5", "224.0.0.1",
])  # fmt: skip
async def test_public_name_with_a_blocked_address_is_refused(address):
    async with running() as s:
        for answer in ([address], ["93.184.216.34", address]):
            s.names["shop.example.com"] = answer
            for request, origin in (
                (f"CONNECT shop.example.com:{s.port} HTTP/1.1\r\nHost: x\r\n\r\n", "https"),
                (f"GET http://shop.example.com:{s.port}/ HTTP/1.1\r\nHost: x\r\n\r\n", "http"),
            ):
                got = await s.raw(request.encode(), grant(f"{origin}://shop.example.com:{s.port}", private=False))
                assert got.startswith(b"HTTP/1.1 403 ") and code_of(got) == "IP_ADDRESS_BLOCKED"
        assert s.target.received == []


async def test_metadata_stays_blocked_for_private_targets():
    async with running() as s:
        s.names["shop.example.com"] = ["169.254.169.254"]
        got = await s.raw(b"CONNECT shop.example.com:443 HTTP/1.1\r\nHost: x\r\n\r\n", grant("https://shop.example.com"))
        assert code_of(got) == "IP_ADDRESS_BLOCKED"


async def test_name_is_looked_up_once_and_the_checked_address_is_used(monkeypatch):
    lookups, connected = [], []

    async def rebinding(host: str, port: int) -> List[str]:
        lookups.append(host)
        return ["93.184.216.34"] if len(lookups) == 1 else ["127.0.0.1"]

    async def connect(host: str, port: int, **kw: Any) -> Any:
        connected.append(host)
        raise OSError

    real = asyncio.open_connection
    async with await EgressProxy(SIGNER, allow_private=False, resolver=rebinding).start("127.0.0.1", 0) as server:
        reader, writer = await real("127.0.0.1", server.sockets[0].getsockname()[1])
        monkeypatch.setattr(proxy_module.asyncio, "open_connection", connect)
        value = base64.b64encode(f"p:{grant('https://shop.example.com', private=False)}".encode()).decode()
        writer.write(f"CONNECT shop.example.com:443 HTTP/1.1\r\nHost: x\r\nProxy-Authorization: Basic {value}\r\n\r\n".encode())
        assert code_of(await reader.read()) == "TARGET_UNREACHABLE"
        writer.close()
    assert (lookups, connected) == (["shop.example.com"], ["93.184.216.34"])


@pytest.mark.parametrize("request_line,code", [
    ("CONNECT other.example.com:443", "ADDRESS_NOT_ALLOWED"),
    ("CONNECT shop.example.com:22", "ADDRESS_NOT_ALLOWED"),
    ("CONNECT shop.example.com.evil.com:443", "ADDRESS_NOT_ALLOWED"),
    ("GET http://shop.example.com/", "ADDRESS_NOT_ALLOWED"),  # only https was allowed
    ("GET http://plain.example.com@evil.com/", "ADDRESS_NOT_ALLOWED"),
    ("GET http://plain.example.com:81/", "ADDRESS_NOT_ALLOWED"),
    ("CONNECT plain.example.com:80", "ADDRESS_NOT_ALLOWED"),  # a tunnel would hide the method
    ("POST http://plain.example.com/", "METHOD_NOT_ALLOWED"),
    ("TRACE http://plain.example.com/", "METHOD_NOT_ALLOWED"),
    ("CONNECT shop.example.com", "REQUEST_INVALID"),
    ("CONNECT user@shop.example.com:443", "REQUEST_INVALID"),
    ("CONNECT https://shop.example.com:443", "REQUEST_INVALID"),
    ("GET https://shop.example.com/", "REQUEST_INVALID"),
    ("GET ftp://plain.example.com/", "REQUEST_INVALID"),
    ("GET /etc/passwd", "REQUEST_INVALID"),
    ("GET http://plain.example.com/#x", "REQUEST_INVALID"),
])  # fmt: skip
async def test_requests_outside_the_policy_are_refused(request_line, code):
    async with running() as s:
        got = await s.raw(f"{request_line} HTTP/1.1\r\nHost: plain.example.com\r\n\r\n".encode(), grant("https://shop.example.com", "http://plain.example.com"))
        assert code_of(got) == code and s.target.received == []


async def test_refusal_arrives_even_if_the_client_is_still_sending():
    async with running() as s:
        head = b"POST http://shop.example.com/ HTTP/1.1\r\nHost: x\r\nContent-Length: 2000000\r\n\r\n"
        got = await s.raw(head + b"x" * 2_000_000, grant("http://shop.example.com"))
        assert code_of(got) == "METHOD_NOT_ALLOWED"


async def test_host_header_cannot_choose_another_site():
    async with running() as s:
        origin = f"http://shop.example.com:{s.port}"
        await s.raw(f"GET {origin}/ HTTP/1.1\r\nHost: internal\r\nConnection: X-Secret, Host\r\nX-Secret: 1\r\n\r\n".encode(), grant(origin))
        head = s.target.received[0].lower()
    assert b"internal" not in head and b"x-secret" not in head and head.count(b"host:") == 1


@pytest.mark.parametrize("headers,body", [
    ("Content-Length: 5\r\nTransfer-Encoding: chunked", "0\r\n\r\nGET /hidden HTTP/1.1\r\nHost: x\r\n\r\n"),
    ("Content-Length: 0\r\nConnection: content-length", "GET /hidden HTTP/1.1\r\nHost: x\r\n\r\n"),
    ("Content-Length: 0", "GET /hidden HTTP/1.1\r\nHost: x\r\n\r\n"),
    ("Content-Length: 1\r\nContent-Length: 2", "ab"),
])  # fmt: skip
async def test_no_second_request_can_be_smuggled(headers, body):
    async with running() as s:
        origin = f"http://shop.example.com:{s.port}"
        token = grant(origin, allow_state_changes=True, allowed_methods=(HttpMethod.POST,))
        await s.raw(f"POST {origin}/ HTTP/1.1\r\nHost: x\r\n{headers}\r\n\r\n{body}".encode(), token)
        assert all(b"hidden" not in received for received in s.target.received)


async def test_body_length_cannot_be_dropped():
    async with running() as s:
        origin = f"http://shop.example.com:{s.port}"
        token = grant(origin, allow_state_changes=True, allowed_methods=(HttpMethod.POST,))
        request = f"POST {origin}/ HTTP/1.1\r\nHost: x\r\nContent-Length: 4\r\nConnection: content-length\r\n\r\nbody"
        assert (await s.raw(request.encode(), token)).endswith(b"hello")
        assert b"content-length: 4" in s.target.received[0].lower() and s.target.received[0].endswith(b"\r\n\r\nbody")


async def test_private_targets_need_the_server_setting():
    async with running(allow_private=False) as s:
        origin = f"http://127.0.0.1:{s.port}"
        assert code_of(await s.raw(f"GET {origin}/ HTTP/1.1\r\nHost: x\r\n\r\n".encode(), grant(origin))) == "PRIVATE_TARGETS_DISABLED"
        assert s.target.received == []


async def test_failures_of_the_target_have_their_own_codes():
    async with running(b"not http at all\r\n\r\n") as s:
        for origin, code in (
            (f"http://shop.example.com:{s.port}", "INVALID_HTTP"),
            ("http://unknown.example.com", "NAME_NOT_RESOLVED"),
            ("http://shop.example.com:1", "TARGET_UNREACHABLE"),
        ):
            async with s.client(grant(origin)) as client:
                response = await client.get(origin)
            assert (response.status_code, response.headers["x-egress-code"]) == (502, code)


# --------------------------------------------------------------------------- passes


async def test_every_request_needs_a_valid_pass(capsys):
    good = grant("https://shop.example.com")
    body, _, signature = good.partition(".")
    wider = base64.urlsafe_b64encode(base64.urlsafe_b64decode(body + "==").replace(b"shop.", b"evil.")).decode().rstrip("=")
    other_key = PassSigner(SecretStr("x" * 32)).issue(
        RUN, TargetPolicy(allowed_origins=("https://shop.example.com",)), soon()
    ).get_secret_value()
    request = b"CONNECT shop.example.com:443 HTTP/1.1\r\nHost: x\r\n\r\n"
    async with running() as s:
        assert code_of(await s.raw(request)) == "PASS_REQUIRED"
        for token in (
            "", "x", ".", "é", body, f"{body}.", f"{wider}.{signature}", f"{good}x", other_key,
            grant("https://shop.example.com", seconds=-1), grant("https://shop.example.com", seconds=3600),
        ):
            got = await s.raw(request, token)
            assert got.startswith(b"HTTP/1.1 407 ") and code_of(got) == "PASS_INVALID"
            assert b"proxy-authenticate: basic" in got.lower()
        twice = request.replace(b"Host: x", b"Host: x\r\nProxy-Authorization: Basic eDp5")
        assert code_of(await s.raw(twice, good)) == "PASS_REQUIRED"
        assert s.target.received == []
    assert good not in capsys.readouterr().out


async def test_open_connections_end_with_the_pass():
    async with running(hang=True) as s:
        started = asyncio.get_running_loop().time()
        token = grant(f"https://shop.example.com:{s.port}", seconds=1)
        await s.raw(f"CONNECT shop.example.com:{s.port} HTTP/1.1\r\nHost: x\r\n\r\nhi".encode(), token, wait=8)
        assert asyncio.get_running_loop().time() - started < 5


def test_key_must_be_long_enough_and_is_never_shown():
    for key in (None, SecretStr(""), SecretStr("MARKED")):
        with pytest.raises(EgressPassError) as error:
            PassSigner(key)
        assert "MARKED" not in str(error.value)


# --------------------------------------------------------------------------- robustness


@pytest.mark.parametrize("scheme", ["http", "https"])
async def test_target_connection_closes_when_the_runner_goes_away(scheme):
    async with running(hang=True) as s:
        address = f"shop.example.com:{s.port}"
        line = f"CONNECT {address}" if scheme == "https" else f"GET http://{address}/"
        value = base64.b64encode(f"p:{grant(f'{scheme}://{address}')}".encode()).decode()
        _, writer = await asyncio.open_connection("127.0.0.1", s.proxy_port)
        writer.write(f"{line} HTTP/1.1\r\nHost: x\r\nProxy-Authorization: Basic {value}\r\n\r\nhi".encode())
        while not s.target.received:
            await asyncio.sleep(0.01)
        writer.transport.abort()
        await asyncio.wait_for(s.target.ended.wait(), 5)


async def test_slow_large_and_broken_requests(monkeypatch):
    monkeypatch.setattr(proxy_module, "HEAD_TIMEOUT", 0.3)
    async with running() as s:
        assert code_of(await s.raw(b"GET http://x")) == "REQUEST_TIMEOUT"
        assert b" 400 " in (await s.raw(b"\x16\x03\x01 tls?\r\n\r\n")).partition(b"\r\n")[0]
        assert b" 400 " in (await s.raw(b"GET / HTTP/1.1\r\nA: " + b"a" * 200_000)).partition(b"\r\n")[0]
        monkeypatch.setattr(proxy_module, "MAX_CONNECTIONS", 0)
        assert code_of(await s.raw(b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n")) == "TOO_MANY_CONNECTIONS"
        monkeypatch.setattr(proxy_module, "MAX_CONNECTIONS", 1)
        assert (await s.raw(b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n")).startswith(b"HTTP/1.1 200 ")


# --------------------------------------------------------------------------- image and deployment


def test_image_has_the_locked_versions_and_needs_nothing_else():
    lock = {p["name"]: p["version"] for p in tomllib.loads((ROOT / "uv.lock").read_text())["package"]}
    lines = (ROOT / "deploy/egress-proxy/requirements.txt").read_text().splitlines()
    pins = dict(line.split("==") for line in lines if line and not line.startswith("#"))
    assert pins == {name: lock[name] for name in pins}
    script = "import sys, qa_agentos.egress.proxy; print(*{m.partition('.')[0] for m in sys.modules} - sys.stdlib_module_names)"
    loaded = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True, env={"PYTHONPATH": str(ROOT / "apps/api/src")})
    extra = {name for name in loaded.stdout.split() if not name.startswith("_")}
    assert extra <= {"qa_agentos", *(name.replace("-", "_") for name in pins)}


def test_compose_keeps_runners_and_internal_ports_closed():
    compose = yaml.safe_load((ROOT / "deploy/docker-compose.yml").read_text())
    services = compose["services"]
    assert compose["networks"]["runners"]["internal"] is True
    egress = services["egress-proxy"]
    assert set(egress["networks"]) == {"runners", "egress"} and "ports" not in egress
    assert egress["read_only"] and egress["cap_drop"] == ["ALL"] and egress["security_opt"] == ["no-new-privileges:true"]
    assert not {re.sub(r"[:=].*", "", key) for key in egress["environment"]} - {"EGRESS_PROXY_KEY", "ALLOW_PRIVATE_TARGETS"}
    for name in ("postgres", "redis", "minio", "hatchet", "litellm"):
        assert "networks" not in services[name]
        assert all(port.startswith("127.0.0.1:") for port in services[name]["ports"]), name
