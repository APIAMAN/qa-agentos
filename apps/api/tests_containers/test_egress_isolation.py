"""The egress proxy as deployed: real image, real Compose networks, real DNS.

Needs Docker, so it is not part of the normal test run:

    uv run pytest apps/api/tests_containers

Everything gets its own Compose project name and is removed afterwards.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote

import pytest
from pydantic import SecretStr
from qa_agentos.egress.passes import PassSigner
from qa_agentos.execution_contracts import TargetPolicy

ROOT = Path(__file__).resolve().parents[3]
PROJECT = f"qa-egress-{uuid.uuid4().hex[:8]}"
KEY = uuid.uuid4().hex * 2
SHOP, INTERNAL = f"{PROJECT}-shop", f"{PROJECT}-internal"
#: Answers every request with the name given as its argument.
SERVER = """
import http.server, sys
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(sys.argv[1].encode())
http.server.HTTPServer(("", 80), H).serve_forever()
"""
#: Fetches a URL, through a proxy if one is given, and prints what happened.
FETCH = """
import json, sys, urllib.error, urllib.request
url, proxy = sys.argv[1:3]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy} if proxy else {}))
try:
    print(json.dumps({"body": opener.open(url, timeout=15 if proxy else 4).read().decode()}))
except urllib.error.HTTPError as e:
    print(json.dumps({"code": e.headers.get("X-Egress-Code")}))
except Exception as e:
    print(json.dumps({"error": str(e)}))
"""


def docker(*args: str, check: bool = True) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=300)
    assert not check or done.returncode == 0, done.stderr
    return done.stdout.strip()


def compose(*args: str, allow_private: bool = True) -> str:
    command = ["docker", "compose", "--env-file", os.devnull, "-p", PROJECT, "-f", str(ROOT / "deploy/docker-compose.yml"), "--profile", "runners", *args]
    environment = {**os.environ, "EGRESS_PROXY_KEY": KEY, "ALLOW_PRIVATE_TARGETS": str(allow_private).lower()}
    done = subprocess.run(command, capture_output=True, text=True, timeout=300, env=environment)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.fixture(scope="module")
def image() -> Iterator[str]:
    try:
        compose("up", "-d", "--build", "--wait", "egress-proxy")
        name = docker("inspect", "-f", "{{.Config.Image}}", compose("ps", "-q", "egress-proxy"))
        # "shop.example.com" looks public, but Docker's DNS gives it a private address.
        docker(
            "run", "-d", "--name", SHOP, "--network", f"{PROJECT}_egress", "--network-alias", "shop.example.com",
            "--network-alias", "shop", "--user", "0", name, "python", "-c", SERVER, "shop",
        )  # fmt: skip
        # Stands for the database and the other internal services, which are on the default network.
        docker("network", "create", INTERNAL)
        docker("run", "-d", "--name", INTERNAL, "--network", INTERNAL, "--network-alias", "postgres", "--user", "0", name, "python", "-c", SERVER, "internal")
        for _ in range(50):
            if docker("exec", SHOP, "python", "-c", FETCH, "http://127.0.0.1/", "").startswith('{"body"'):
                break
            time.sleep(0.2)
        yield name
    finally:
        docker("rm", "-f", SHOP, INTERNAL, check=False)
        docker("network", "rm", INTERNAL, check=False)
        compose("down", "--rmi", "local")


def address(container: str) -> str:
    networks = json.loads(docker("inspect", "-f", "{{json .NetworkSettings.Networks}}", container))
    return str(next(iter(networks.values()))["IPAddress"])


def fetch(image: str, url: str, *origins: str, private: bool = True) -> Any:
    """Fetch ``url`` from where a runner would be. Without ``origins`` it ignores the proxy."""
    proxy = ""
    if origins:
        policy = TargetPolicy(allowed_origins=origins, allow_private_network=private)
        token = PassSigner(SecretStr(KEY)).issue(uuid.uuid4(), policy, datetime.now(timezone.utc) + timedelta(minutes=5))
        proxy = f"http://pass:{quote(token.get_secret_value())}@egress-proxy:3128"
    return json.loads(docker("run", "--rm", "--network", f"{PROJECT}_runners", image, "python", "-c", FETCH, url, proxy))


def test_runner_reaches_the_target_only_through_the_proxy(image):
    assert fetch(image, "http://shop/", "http://shop") == {"body": "shop"}
    for url in ("http://shop/", f"http://{address(SHOP)}/", "http://1.1.1.1/", "http://example.com/"):
        assert "error" in fetch(image, url), url


def test_public_name_with_a_private_address_is_blocked(image):
    url = "http://shop.example.com"
    assert fetch(image, url, url) == {"body": "shop"}  # the name works when private addresses are allowed
    assert fetch(image, url, url, private=False) == {"code": "IP_ADDRESS_BLOCKED"}


def test_internal_services_and_metadata_are_out_of_reach(image):
    for url in ("http://postgres/", f"http://{address(INTERNAL)}/"):
        assert "error" in fetch(image, url), url
        assert fetch(image, url, url.rstrip("/"))["code"] in ("NAME_NOT_RESOLVED", "TARGET_UNREACHABLE"), url
    assert fetch(image, "http://169.254.169.254/", "http://shop") == {"code": "ADDRESS_NOT_ALLOWED"}


def test_proxy_container_is_locked_down(image):
    container = compose("ps", "-q", "egress-proxy")
    status = docker("exec", container, "cat", "/proc/1/status")
    assert "Uid:\t65534" in status and "CapEff:\t0000000000000000" in status and "NoNewPrivs:\t1" in status
    write = docker("exec", container, "python", "-c", "try: open('/app/x', 'w')\nexcept OSError as e: print(e.strerror)")
    assert write == "Read-only file system"
    host = json.loads(docker("inspect", "-f", "{{json .HostConfig}}", container))
    assert host["Memory"] == 256 * 1024 * 1024 and host["PidsLimit"] == 64 and not host["PortBindings"] and not host["Binds"]
    assert KEY not in docker("logs", container)


def test_private_targets_are_off_unless_the_server_allows_them(image):
    compose("up", "-d", "--wait", "egress-proxy", allow_private=False)
    assert fetch(image, "http://shop/", "http://shop") == {"code": "PRIVATE_TARGETS_DISABLED"}
