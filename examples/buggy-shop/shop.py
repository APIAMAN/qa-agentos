"""A small shop API to try the API tests on. Python's standard library only.

    python shop.py --port 8200                         # works as described in openapi.yaml
    python shop.py --port 8200 --bugs all              # with every planted bug
    python shop.py --port 8200 --bugs wrong-total      # with one of them

Everything is kept in memory. The logins below are demo values, not secrets.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, FrozenSet, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

API_KEY = "demo-shop-key"
USER, PASSWORD = "demo-auditor", "demo-auditor-password"
CLIENT_ID, CLIENT_SECRET = "demo-client", "demo-client-secret"
STAFF_TOKEN = "demo-staff-token"

#: Name of each bug and what is wrong.
BUGS: Dict[str, str] = {
    "price-as-text": "GET /products/{productId} returns the price as text",
    "crash-at-maximum": "POST /products fails with 500 for the largest allowed stock",
    "accepts-missing-name": "POST /products accepts a product without a name",
    "orders-without-login": "GET /orders answers without a login",
    "any-basic-login": "GET /reports/sales accepts any user and password",
    "limit-ignored": "GET /products accepts a limit above the maximum",
    "wrong-total": "the total of an order ignores the quantity",
    "delete-keeps-product": "a deleted product can still be read",
    "stock-not-reduced": "an order does not reduce the stock",
    "oversells": "more can be ordered than is in stock",
    "order-read-wrong": "reading an order returns the wrong quantity",
    "total-not-counted": "the total of GET /products does not count new products",
}


class Refused(Exception):
    def __init__(self, status: int, message: str, headers: Optional[Dict[str, str]] = None) -> None:
        self.status, self.message, self.headers = status, message, headers or {}


class Shop:
    def __init__(self, bugs: FrozenSet[str] = frozenset()) -> None:
        if unknown := bugs - set(BUGS):
            raise ValueError(f"unknown bugs: {', '.join(sorted(unknown))}")
        self.bugs = bugs
        self.lock = threading.Lock()
        self.products: Dict[int, Dict[str, Any]] = {
            1: {"id": 1, "name": "Coffee mug", "price": 12.5, "stock": 100000},
            2: {"id": 2, "name": "Notebook", "price": 4.0, "stock": 100000},
        }
        self.orders: Dict[int, Dict[str, Any]] = {}
        self.deleted: Dict[int, Dict[str, Any]] = {}
        self.next_id = 100
        self.tokens: Dict[str, float] = {}

    def new_id(self) -> int:
        self.next_id += 1
        return self.next_id

    # ------------------------------------------------------------- logins

    def token(self, headers: Any, form: Dict[str, List[str]]) -> Tuple[int, Any]:
        client = _basic(headers) or ((form.get("client_id") or [""])[0], (form.get("client_secret") or [""])[0])
        if client != (CLIENT_ID, CLIENT_SECRET):
            raise Refused(401, "unknown client")
        if form.get("grant_type") != ["client_credentials"]:
            raise Refused(400, "unsupported grant type")
        token = f"demo-access-{self.new_id()}-{int(time.time())}"
        self.tokens[token] = time.time() + 300
        return 200, {"access_token": token, "token_type": "Bearer", "expires_in": 300}

    def need_client(self, headers: Any) -> None:
        token = _bearer(headers)
        if self.tokens.get(token, 0) < time.time():
            raise Refused(401, "a valid access token is needed")

    # ------------------------------------------------------------- operations

    def list_products(self, query: Dict[str, List[str]]) -> Tuple[int, Any]:
        try:
            limit = int((query.get("limit") or ["20"])[0])
        except ValueError:
            raise Refused(400, "limit must be a number") from None
        if limit < 1 or (limit > 100 and "limit-ignored" not in self.bugs):
            raise Refused(400, "limit must be between 1 and 100")
        return 200, {"items": list(self.products.values())[:limit], "total": 2 if "total-not-counted" in self.bugs else len(self.products)}

    def create_product(self, body: Any) -> Tuple[int, Any]:
        name, price, stock = body.get("name"), body.get("price"), body.get("stock", 0)
        if name is None and "accepts-missing-name" in self.bugs:
            name = "unnamed"
        if not isinstance(name, str) or not 1 <= len(name) <= 80:
            raise Refused(400, "name must have 1 to 80 characters")
        if not _number(price) or price < 0:
            raise Refused(400, "price must be a number from 0")
        if not isinstance(stock, int) or isinstance(stock, bool) or not 0 <= stock <= 1000:
            raise Refused(400, "stock must be a whole number from 0 to 1000")
        if stock == 1000 and "crash-at-maximum" in self.bugs:
            raise RuntimeError("stock overflow")
        product = {"id": self.new_id(), "name": name, "price": price, "stock": stock}
        self.products[product["id"]] = product
        return 201, product

    def get_product(self, product_id: int) -> Tuple[int, Any]:
        product = self.products.get(product_id)
        if product is None and "delete-keeps-product" in self.bugs:
            product = self.deleted.get(product_id)
        if product is None:
            raise Refused(404, "no such product")
        return 200, {**product, "price": str(product["price"])} if "price-as-text" in self.bugs else product

    def delete_product(self, product_id: int) -> Tuple[int, Any]:
        product = self.products.pop(product_id, None)
        if product is None:
            raise Refused(404, "no such product")
        self.deleted[product_id] = product
        return 204, None

    def create_order(self, body: Any) -> Tuple[int, Any]:
        product_id, quantity = body.get("productId"), body.get("quantity")
        if not isinstance(product_id, int) or isinstance(product_id, bool):
            raise Refused(400, "productId must be a whole number")
        if not isinstance(quantity, int) or isinstance(quantity, bool) or not 1 <= quantity <= 50:
            raise Refused(400, "quantity must be a whole number from 1 to 50")
        product = self.products.get(product_id)
        if product is None:
            raise Refused(422, "no such product")
        if product["stock"] < quantity and "oversells" not in self.bugs:
            raise Refused(409, "not enough in stock")
        if "stock-not-reduced" not in self.bugs:
            product["stock"] = max(0, product["stock"] - quantity)
        total = product["price"] * (1 if "wrong-total" in self.bugs else quantity)
        order = {"id": self.new_id(), "productId": product_id, "quantity": quantity, "total": round(total, 2), "status": "open"}
        self.orders[order["id"]] = order
        return 201, order

    def get_order(self, order_id: int) -> Tuple[int, Any]:
        if order_id not in self.orders:
            raise Refused(404, "no such order")
        order = self.orders[order_id]
        return 200, {**order, "quantity": 1} if "order-read-wrong" in self.bugs else order

    # ------------------------------------------------------------- routing

    def answer(self, method: str, url: str, headers: Any, content: bytes) -> Tuple[int, Any]:
        parts = urlsplit(url)
        path, query = parts.path, parse_qs(parts.query, keep_blank_values=True)
        if method == "POST" and path == "/oauth/token":
            return self.token(headers, parse_qs(content.decode("utf-8", "replace")))
        if not path.startswith("/v1/"):
            raise Refused(404, "no such address")
        path = path[3:]
        number = re.fullmatch(r"/(products|orders)/([^/]+)", path)
        item_id = 0
        if number:
            if not re.fullmatch(r"[0-9]{1,18}", number[2], re.ASCII) or int(number[2]) < 1:
                raise Refused(400, "the id must be a whole number from 1")
            item_id = int(number[2])
        kind = number[1] if number else ""

        if path == "/products" and method == "GET":
            return self.list_products(query)
        if kind == "products" and method == "GET":
            return self.get_product(item_id)
        if (path == "/products" and method == "POST") or (kind == "products" and method == "DELETE"):
            if headers.get("X-Shop-Key") != API_KEY:
                raise Refused(401, "a valid key is needed")
            return self.create_product(_json(content)) if method == "POST" else self.delete_product(item_id)
        if path == "/orders" and method in ("GET", "POST"):
            if method == "POST" or "orders-without-login" not in self.bugs:
                self.need_client(headers)
            return self.create_order(_json(content)) if method == "POST" else (200, {"items": list(self.orders.values())[-50:]})
        if kind == "orders" and method == "GET":
            self.need_client(headers)
            return self.get_order(item_id)
        if path == "/reports/sales" and method == "GET":
            login = _basic(headers)
            if login is None or (login != (USER, PASSWORD) and "any-basic-login" not in self.bugs):
                raise Refused(401, "a valid user and password are needed")
            return 200, {"orders": len(self.orders), "revenue": round(sum(o["total"] for o in self.orders.values()), 2)}
        if path == "/me" and method == "GET":
            if _bearer(headers) != STAFF_TOKEN:
                raise Refused(401, "a valid token is needed")
            return 200, {"name": "Demo staff", "role": "staff"}
        raise Refused(404, "no such address")


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _json(content: bytes) -> Any:
    try:
        body = json.loads(content)
    except ValueError:
        raise Refused(400, "the body must be JSON") from None
    if not isinstance(body, dict):
        raise Refused(400, "the body must be an object")
    return body


def _bearer(headers: Any) -> str:
    kind, _, token = (headers.get("Authorization") or "").partition(" ")
    return token if kind.lower() == "bearer" else ""


def _basic(headers: Any) -> Optional[Tuple[str, str]]:
    kind, _, encoded = (headers.get("Authorization") or "").partition(" ")
    if kind.lower() != "basic":
        return None
    try:
        user, _, password = base64.b64decode(encoded, validate=True).decode().partition(":")
    except ValueError:
        return None
    return user, password


def make_server(port: int = 0, bugs: FrozenSet[str] = frozenset(), host: str = "127.0.0.1") -> ThreadingHTTPServer:
    shop = Shop(bugs)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        wbufsize = -1  # send headers and body together

        def handle_request(self) -> None:
            content = self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 1_000_000))
            try:
                with shop.lock:
                    status, body = shop.answer(self.command, self.path, self.headers, content)
                    data = b"" if body is None else json.dumps(body).encode()
            except Refused as exc:
                status, data = exc.status, json.dumps({"error": exc.message}).encode()
            except Exception as exc:
                status, data = 500, json.dumps({"error": f"internal error: {exc}"}).encode()
            self.send_response(status)
            if data:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_DELETE = do_PUT = do_PATCH = handle_request

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.shop = shop  # type: ignore[attr-defined]
    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8200)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--bugs", default="", help=f"'all', or some of: {', '.join(BUGS)}")
    args = parser.parse_args()
    bugs = frozenset(BUGS) if args.bugs == "all" else frozenset(b for b in args.bugs.split(",") if b)
    server = make_server(args.port, bugs, args.host)
    print(f"Shop on http://{args.host}:{args.port}/v1, bugs: {', '.join(sorted(bugs)) or 'none'}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
