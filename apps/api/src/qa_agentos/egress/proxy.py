"""HTTP proxy that only opens connections an egress pass allows.

For every connection it checks the pass, the address (scheme, host and port) and, for plain HTTP, the
method. Then it resolves the host itself, checks **every** IP address, and connects to a checked IP
address, never to the name: a second lookup could give another answer (DNS rebinding).

- HTTPS uses ``CONNECT``. The proxy sees only host and port, so the runner must enforce the methods.
- Plain HTTP is parsed and written anew, one request per connection, so nothing can be hidden in it.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import re
import socket
import sys
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import h11

from qa_agentos.egress.passes import EgressPass, EgressPassError, PassSigner

#: Resolves a host and port to IP addresses.
Resolver = Callable[[str, int], Awaitable[List[str]]]

READ_SIZE = 64 * 1024
MAX_HEAD_BYTES = 64 * 1024
MAX_CONNECTIONS = 256
HEAD_TIMEOUT = 10.0
CONNECT_TIMEOUT = 10.0
#: How long the last bytes may take to reach a slow reader.
CLOSE_TIMEOUT = 5.0
LINGER_TIMEOUT = 2.0
_MAX_ADDRESSES_TRIED = 3
_AUTHORITY = re.compile(r"(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]+):[0-9]{1,5}", re.ASCII)
#: Belong to one connection, so they are never passed on (RFC 9110, 7.6.1). Without ``Upgrade`` a plain
#: connection stays HTTP.
_HOP_BY_HOP = frozenset(
    (b"connection", b"keep-alive", b"proxy-connection", b"proxy-authorization", b"proxy-authenticate", b"te", b"trailer",
     b"transfer-encoding", b"upgrade", b"expect", b"host")
)  # fmt: skip

Stream = Tuple[asyncio.StreamReader, asyncio.StreamWriter]


class Refused(Exception):
    """The connection is not allowed or not possible. ``code`` tells the runner why."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


def log(event: str, **fields: Any) -> None:
    """One JSON line. Never log paths, queries, headers or passes: they may hold secrets."""
    record = {"timestamp": datetime.now(timezone.utc).isoformat(), "event": event, **fields}
    print(json.dumps(record), file=sys.stdout, flush=True)


async def resolve(host: str, port: int) -> List[str]:
    found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    return list(dict.fromkeys(str(entry[4][0]) for entry in found))


class EgressProxy:
    def __init__(self, signer: PassSigner, *, allow_private: bool, resolver: Resolver = resolve) -> None:
        self._signer = signer
        self._allow_private = allow_private
        self._resolve = resolver
        self._open = 0

    async def start(self, host: str, port: int) -> asyncio.Server:
        return await asyncio.start_server(self._handle, host, port)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._open += 1
        try:
            await self._serve(reader, writer)
        except (OSError, asyncio.IncompleteReadError, h11.ProtocolError):
            pass  # one side went away or stopped speaking HTTP
        finally:
            self._open -= 1
            await _close(writer)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        client = h11.Connection(h11.SERVER, max_incomplete_event_size=MAX_HEAD_BYTES)
        seen: Dict[str, Any] = {}
        upstream: Optional[Stream] = None
        try:
            if self._open > MAX_CONNECTIONS:
                raise Refused(503, "TOO_MANY_CONNECTIONS")
            request = await self._read_head(client, reader)
            if request is None:
                return
            if request.method == b"GET" and request.target == b"/health":
                await _answer(client, writer, 200, "OK")
                return
            granted = self._authenticate(request)
            seen["execution_id"] = str(granted.execution_id)
            connect = request.method == b"CONNECT"
            url = self._allowed_url(request, granted, seen)
            upstream = await self._connect(url.hostname or "", url.port or (443 if connect else 80), granted)
            log("allowed", **seen)
            left = (granted.expires_at - datetime.now(timezone.utc)).total_seconds()
            async with asyncio.timeout(left):
                if connect:
                    await self._tunnel(client, (reader, writer), upstream)
                else:
                    await self._forward(client, request, url, (reader, writer), upstream)
        except Refused as exc:
            log("refused", code=exc.code, **seen)
            await _answer(client, writer, exc.status, exc.code)
            await _read_rest(reader, writer)
        except TimeoutError:
            log("closed", code="PASS_EXPIRED", **seen)
        finally:
            if upstream is not None:
                await _close(upstream[1])

    async def _read_head(self, client: h11.Connection, reader: asyncio.StreamReader) -> Optional[h11.Request]:
        try:
            async with asyncio.timeout(HEAD_TIMEOUT):
                event = await _next_event(client, reader)
        except TimeoutError:
            raise Refused(408, "REQUEST_TIMEOUT") from None
        except h11.RemoteProtocolError:
            raise Refused(400, "REQUEST_INVALID") from None
        return event if isinstance(event, h11.Request) else None

    def _authenticate(self, request: h11.Request) -> EgressPass:
        values = [value for name, value in request.headers if name == b"proxy-authorization"]
        if len(values) != 1 or not values[0].lower().startswith(b"basic "):
            raise Refused(407, "PASS_REQUIRED")
        try:
            token = base64.b64decode(values[0][6:].strip(), validate=True).decode("ascii").partition(":")[2]
            return self._signer.verify(token)
        except (binascii.Error, UnicodeDecodeError, EgressPassError):
            raise Refused(407, "PASS_INVALID") from None

    def _allowed_url(self, request: h11.Request, granted: EgressPass, seen: Dict[str, Any]) -> Any:
        try:
            target, method = request.target.decode("ascii"), request.method.decode("ascii")
            if method == "CONNECT":
                if not _AUTHORITY.fullmatch(target):
                    raise ValueError
                target = f"https://{target}"
            elif not target.lower().startswith("http://") or "#" in target:
                raise ValueError
            url = urlsplit(target)
            seen.update(host=(url.hostname or "")[:255], port=url.port)
        except ValueError:
            raise Refused(400, "REQUEST_INVALID") from None
        if not granted.policy.allows_url(target):
            raise Refused(403, "ADDRESS_NOT_ALLOWED")
        if method != "CONNECT" and not granted.policy.allows_method(method):
            raise Refused(403, "METHOD_NOT_ALLOWED")
        return url

    async def _connect(self, host: str, port: int, granted: EgressPass) -> Stream:
        if granted.policy.allow_private_network and not self._allow_private:
            raise Refused(403, "PRIVATE_TARGETS_DISABLED")
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT):
                addresses = await self._resolve(host, port)
        except (OSError, UnicodeError, TimeoutError):
            raise Refused(502, "NAME_NOT_RESOLVED") from None
        # One blocked address refuses the name: a mixed answer is how rebinding attacks look.
        if not addresses or not all(granted.policy.allows_address(address) for address in addresses):
            raise Refused(403, "IP_ADDRESS_BLOCKED")
        for address in addresses[:_MAX_ADDRESSES_TRIED]:
            try:
                async with asyncio.timeout(CONNECT_TIMEOUT):
                    return await asyncio.open_connection(address, port)
            except (OSError, TimeoutError):
                continue
        raise Refused(502, "TARGET_UNREACHABLE")

    async def _tunnel(self, client: h11.Connection, near: Stream, far: Stream) -> None:
        early, _ = client.trailing_data
        near[1].write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await near[1].drain()
        if early:
            far[1].write(early)
        # A TLS client or server that stops sending is done, so the first end closes both directions.
        await _first(_copy(near[0], far[1]), _copy(far[0], near[1]))

    async def _forward(self, client: h11.Connection, request: h11.Request, url: Any, near: Stream, far: Stream) -> None:
        target = h11.Connection(h11.CLIENT, max_incomplete_event_size=MAX_HEAD_BYTES)
        path = (url.path or "/") + (f"?{url.query}" if url.query else "")
        headers = [(b"Host", url.netloc.encode("ascii")), *_end_to_end(request.headers), (b"Connection", b"close")]
        if any(name == b"transfer-encoding" for name, _ in request.headers):
            headers.append((b"Transfer-Encoding", b"chunked"))
        far[1].write(target.send(h11.Request(method=request.method, target=path, headers=headers)) or b"")

        async def send_request() -> None:
            while True:
                if client.they_are_waiting_for_100_continue:
                    near[1].write(client.send(h11.InformationalResponse(status_code=100, headers=[])) or b"")
                event = await _next_event(client, near[0])
                finished = not isinstance(event, h11.Data)
                # Trailers could repeat a header that was checked, so they are dropped.
                data = target.send(h11.EndOfMessage() if finished else event) or b""
                try:
                    far[1].write(data)
                    await far[1].drain()
                except OSError:
                    finished = True  # the target may have answered without reading everything
                if finished:
                    break
            while await near[0].read(READ_SIZE):
                pass
            raise ConnectionResetError("the client went away")

        async def send_response() -> None:
            while True:
                event = await _next_event(target, far[0])
                if isinstance(event, h11.InformationalResponse):
                    continue
                if isinstance(event, h11.Response):
                    framing = [(n, v) for n, v in event.headers if n == b"transfer-encoding"]
                    event = h11.Response(
                        status_code=event.status_code,
                        reason=event.reason,
                        # Only this proxy may say why a request was refused.
                        headers=[
                            *(h for h in _end_to_end(event.headers) if h[0] != b"x-egress-code"),
                            *framing,
                            (b"Connection", b"close"),
                        ],
                    )
                elif isinstance(event, h11.EndOfMessage):
                    event = h11.EndOfMessage()
                elif not isinstance(event, h11.Data):
                    return
                near[1].write(client.send(event) or b"")
                await near[1].drain()
                if isinstance(event, h11.EndOfMessage):
                    return

        try:
            await _first(send_response(), send_request())  # sending only ends first if it fails
        except h11.RemoteProtocolError:
            raise Refused(502, "INVALID_HTTP") from None


def _end_to_end(headers: Any) -> List[Tuple[bytes, bytes]]:
    listed = {
        item.strip().lower() for name, value in headers if name == b"connection" for item in value.split(b",") if item.strip()
    }
    # A sender must not be able to drop the length of the body by naming it here.
    dropped = _HOP_BY_HOP | (listed - {b"content-length"})
    return [(name, value) for name, value in headers if name not in dropped]


async def _next_event(connection: h11.Connection, reader: asyncio.StreamReader) -> Any:
    while (event := connection.next_event()) is h11.NEED_DATA:
        connection.receive_data(await reader.read(READ_SIZE))
    return event


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(READ_SIZE):
        writer.write(data)
        await writer.drain()


async def _first(*work: Awaitable[None]) -> None:
    """Run until one direction ends, and stop the other."""
    tasks = [asyncio.ensure_future(item) for item in work]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in tasks:
            if task.done():
                task.result()
                return
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _answer(client: h11.Connection, writer: asyncio.StreamWriter, status: int, code: str) -> None:
    if client.our_state not in (h11.IDLE, h11.SEND_RESPONSE):
        return  # the answer has already begun
    body = json.dumps({"code": code}).encode("ascii")
    headers = [("Content-Type", "application/json"), ("Content-Length", str(len(body))), ("X-Egress-Code", code), ("Connection", "close")]
    if status == 407:
        headers.append(("Proxy-Authenticate", 'Basic realm="egress"'))
    try:
        # The reason is all that most clients show for a refused CONNECT.
        writer.write(client.send(h11.Response(status_code=status, reason=code, headers=headers)) or b"")
        writer.write(client.send(h11.Data(data=body)) or b"")
        writer.write(client.send(h11.EndOfMessage()) or b"")
    except h11.LocalProtocolError:
        writer.write(f"HTTP/1.1 {status} {code}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode("ascii"))
    await writer.drain()


async def _read_rest(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Closing while the client still sends would reset the connection, and it would never see the answer."""
    writer.write_eof()
    try:
        async with asyncio.timeout(LINGER_TIMEOUT):
            while await reader.read(READ_SIZE):
                pass
    except TimeoutError:
        pass


async def _close(writer: asyncio.StreamWriter) -> None:
    writer.close()
    try:
        await asyncio.wait_for(writer.wait_closed(), CLOSE_TIMEOUT)
    except OSError:
        pass
    except TimeoutError:
        writer.transport.abort()
