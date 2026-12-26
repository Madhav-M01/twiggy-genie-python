"""HTTP entry point for the commerce API, MCP, and streaming Genie chat."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime
from pathlib import Path
from threading import Lock
from time import monotonic, sleep
from urllib.parse import unquote, urlsplit
import json
import logging
import os
import re

from catalog import Catalog
from commerce import Commerce, Problem, require
from genie import Genie
from mcp import MODERN, call_tool, rpc, rpc_error

ROOT = Path(__file__).resolve().parent
STATIC = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/styles.css": ("styles.css", "text/css")}
API_TOOLS = {("POST", "/api/restaurants/search"): "search_restaurants", ("POST", "/api/cart/items"): "add_to_cart",
             ("GET", "/api/cart"): "view_cart", ("POST", "/api/orders/preview"): "preview_order",
             ("POST", "/api/orders"): "place_order"}
LOGGER = logging.getLogger("twiggy")

class App(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, commerce, eval_enabled=True, trust_proxy=False, allowed_origins=()):
        super().__init__(address, Handler)
        self.commerce, self.eval_enabled = commerce, eval_enabled
        self.trust_proxy, self.allowed_origins = trust_proxy, set(allowed_origins)
        self.active_chats, self.rates, self.guard = set(), {}, Lock()

    def rate(self, key, maximum):
        period = int(monotonic() // 60)
        with self.guard:
            if len(self.rates) > 5000:
                self.rates = {key: entry for key, entry in self.rates.items() if entry[0] == period}
            bucket, count = self.rates.get(key, (period, 0))
            count = count + 1 if bucket == period else 1
            self.rates[key] = period, count
            require(count <= maximum, "RATE_LIMIT", "Try again in a minute.", 429)

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Twiggy/1"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def handle(self):
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True

    def log_message(self, message, *args):
        LOGGER.info("%s %s", self.client_address[0], message % args)

    def headers_for(self, status, media=None, length=None):
        self.send_response(status)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'")
        if media:
            self.send_header("Content-Type", media)
        if length is not None:
            self.send_header("Content-Length", str(length))
        if self.origin:
            self.send_header("Access-Control-Allow-Origin", self.origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, MCP-Protocol-Version, "
                             "Mcp-Session-Id, Mcp-Method, Mcp-Name, Last-Event-ID")
            self.send_header("Access-Control-Expose-Headers", "WWW-Authenticate, MCP-Protocol-Version")

    def json(self, status, payload, headers=None):
        wire = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8") if payload is not None else b""
        self.headers_for(status, "application/json; charset=utf-8", len(wire))
        self.send_header("Cache-Control", "no-store")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if wire:
            self.wfile.write(wire)

    def body(self):
        content_length = self.headers.get("Content-Length", "")
        require(content_length.isascii() and content_length.isdigit() and len(content_length) < 10,
                "INVALID_LENGTH", "Provide a JSON request body.", 411)
        length = int(content_length)
        if not 0 < length <= 65536:
            self.close_connection = True
            raise Problem("PAYLOAD_TOO_LARGE", "Use a nonempty request up to 64 KiB.", 413)
        def reject_constant(value):
            raise ValueError("Invalid JSON constant " + value)
        try:
            return json.loads(self.rfile.read(length), parse_constant=reject_constant)
        except (ValueError, UnicodeError) as error:
            raise Problem("INVALID_JSON", "Provide valid JSON.") from error

    def object_body(self):
        payload = self.body()
        require(isinstance(payload, dict), "INVALID_ARGUMENT", "Provide a JSON object.")
        return payload

    def sse(self):
        self.streaming = True
        self.close_connection = True
        self.headers_for(200, "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()

        def emit(kind, payload):
            self.wfile.write(f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode())
            self.wfile.flush()
        return emit

    def parse_origin(self, path):
        origin = self.headers.get("Origin")
        if not origin or (path != "/mcp" and not path.startswith("/api/")):
            return
        scheme = "https" if self.server.trust_proxy and self.headers.get("X-Forwarded-Proto") == "https" else "http"
        own = scheme + "://" + self.headers.get("Host", "")
        inspector = path == "/mcp" and re.fullmatch(r"https?://(?:localhost|127\.0\.0\.1):6274", origin)
        require(origin == own or origin in self.server.allowed_origins or inspector, "INVALID_ORIGIN", "Origin is not allowed.", 403)
        self.origin = origin

    def ip(self):
        if self.server.trust_proxy and self.headers.get("X-Forwarded-For"):
            return self.headers["X-Forwarded-For"].split(",")[-1].strip()
        return self.client_address[0]

    def run_mcp(self, user):
        if self.command != "POST":
            return self.json(405, {"message": "Use POST for this stateless MCP endpoint."}, {"Allow": "POST, OPTIONS"})
        header = self.headers.get("Accept", "")
        modern = self.headers.get("MCP-Protocol-Version") == MODERN or self.headers.get("Mcp-Method") == "server/discover"
        if "application/json" not in header or ("text/event-stream" not in header and not modern):
            return self.json(406, rpc_error(None, -32600, "Accept application/json and text/event-stream"))
        try:
            message = self.body()
        except Problem as problem:
            if problem.code != "INVALID_JSON":
                raise
            return self.json(400, rpc_error(None, -32700, "Parse error"))
        status, answer = rpc(self.server.commerce, user, message, self.headers)
        headers = {}
        if answer and isinstance(message, dict) and message.get("method") == "initialize" and "result" in answer:
            headers["MCP-Protocol-Version"] = answer["result"]["protocolVersion"]
        return self.json(status, answer, headers)

    def chat(self, user, token):
        self.server.rate(("chat", user["id"]), 45)
        raw = self.object_body()
        text, chat_id = raw.get("message"), raw.get("conversation_id")
        require(isinstance(text, str) and 0 < len(text.strip()) <= 1500, "INVALID_CHAT", "Provide a message of 1 to 1,500 characters.")
        require(isinstance(chat_id, str) and re.fullmatch(r"[a-zA-Z0-9-]{1,64}", chat_id), "INVALID_CHAT", "Provide a conversation ID.")
        turn_id = raw.get("turn_id")
        require(turn_id is None or isinstance(turn_id, str) and re.fullmatch(r"[a-zA-Z0-9-]{1,64}", turn_id),
                "INVALID_CHAT", "Provide a valid turn ID.")
        with self.server.guard:
            require(user["id"] not in self.server.active_chats, "CHAT_BUSY", "Wait for the current message to finish.", 409)
            self.server.active_chats.add(user["id"])
        try:
            commerce = self.server.commerce
            saved = commerce.load_chat(user, chat_id)
            turns = saved.get("turns", [])
            previous = next((turn for turn in reversed(turns) if turn_id and turn["id"] == turn_id), None)
            if previous and previous["message"] != text.strip():
                raise Problem("TURN_CONFLICT", "That turn ID belongs to a different message.", 409)
            stream = self.sse()
            connected = True

            def emit(kind, payload):
                nonlocal connected
                if connected:
                    try:
                        stream(kind, payload)
                    except (BrokenPipeError, ConnectionResetError, TimeoutError):
                        connected = False

            if previous:
                for payload in previous["activity"]:
                    emit("tool", payload)
                emit("cart", commerce.cart(user))
                if previous.get("order_id"):
                    emit("order", commerce.track(user, {"order_id": previous["order_id"]}))
                result = previous["result"].copy()
                if previous is not turns[-1]:
                    result["choices"] = []
                elif "Yes" in result["choices"] and not self.pending_is_current(user, saved.get("dialogue", {})):
                    result["choices"] = ["Review my cart"]
                emit("done", result)
                return

            activity, order_id = [], None

            def record(kind, payload):
                nonlocal order_id
                if kind == "tool":
                    activity.append(payload)
                elif kind == "order":
                    order_id = payload["order_id"]
                emit(kind, payload)

            genie = Genie(commerce, commerce.authenticate(token), saved.get("dialogue", saved), record)
            result = genie.respond(text.strip())
            turns.append({"id": turn_id, "message": text.strip(), "result": result, "activity": activity, "order_id": order_id})
            commerce.save_chat(user, chat_id, {"dialogue": genie.state, "turns": turns[-30:]})
            for offset in range(0, len(result["reply"]), 34):
                emit("delta", {"text": result["reply"][offset:offset + 34]})
            emit("done", result)
        finally:
            with self.server.guard:
                self.server.active_chats.discard(user["id"])

    def pending_is_current(self, user, state):
        pending = state.get("pending") or {}
        if not pending.get("expires_at"):
            return False
        commerce = self.server.commerce
        return (datetime.fromisoformat(pending["expires_at"]).timestamp() > commerce.clock()
                and pending["revision"] == commerce.cart(user)["revision"])

    def chat_history(self, user, chat_id):
        saved = self.server.commerce.load_chat(user, chat_id)
        turns = saved.get("turns", [])
        history = [{"id": turn["id"], "message": turn["message"], "reply": turn["result"]["reply"],
                    "activity": turn["activity"]} for turn in turns]
        choices = turns[-1]["result"]["choices"] if turns else []
        if "Yes" in choices and not self.pending_is_current(user, saved.get("dialogue", {})):
            choices = ["Review my cart"]
        return self.json(200, {"turns": history, "choices": choices})

    def order_stream(self, user, token, order_id):
        commerce = self.server.commerce
        query = {"order_id": order_id}
        order = commerce.track(user, query)
        emit = self.sse()
        emit("order", order)
        deadline = monotonic() + 90
        while order["status"] not in ("CANCELLED", "DELIVERED") and monotonic() < deadline:
            sleep(1)
            commerce.authenticate(token)
            update = commerce.track(user, query)
            if update["status"] != order["status"]:
                emit("order", update)
                order = update

    def handle_route(self):
        self.origin, self.streaming = None, False
        commerce = self.server.commerce
        method = self.command
        try:
            try:
                path = urlsplit(self.path).path
            except ValueError as error:
                raise Problem("INVALID_PATH", "Provide a valid request path.") from error
            self.parse_origin(path)
            if method == "OPTIONS":
                return self.json(204, None)
            if method == "GET" and path in STATIC:
                file, media = STATIC[path]
                wire = (ROOT / "public" / file).read_bytes()
                self.headers_for(200, media + "; charset=utf-8", len(wire))
                self.end_headers()
                self.wfile.write(wire)
                return
            if (method, path) == ("GET", "/health"):
                return self.json(200, {"ok": True, "restaurants": len(commerce.catalog.restaurants), "dishes": len(commerce.catalog.dishes)})
            if (method, path) == ("GET", "/api/cities"):
                return self.json(200, {"cities": commerce.catalog.cities})
            if method == "POST" and path in ("/api/auth/signup", "/api/auth/login"):
                self.server.rate(("auth", self.ip()), 15)
                if path.endswith("signup"):
                    return self.json(201, commerce.signup(self.object_body()))
                return self.json(200, commerce.login(self.object_body()))
            if (method, path) == ("POST", "/api/eval/token"):
                require(self.server.eval_enabled, "NOT_FOUND", "Endpoint not found.", 404)
                self.server.rate(("eval", self.ip()), 160)
                return self.json(201, commerce.eval_token(self.object_body()))
            require(path == "/mcp" or path.startswith("/api/"), "NOT_FOUND", "Page not found.", 404)
            authorization = re.fullmatch(r"Bearer ([^\s]+)", self.headers.get("Authorization", ""), re.I)
            token = authorization[1] if authorization else ""
            user = commerce.authenticate(token)
            if path == "/mcp":
                return self.run_mcp(user)
            if (method, path) == ("POST", "/api/auth/logout"):
                commerce.logout(token)
                return self.json(204, None)
            if (method, path) == ("GET", "/api/profile"):
                return self.json(200, {"email": user["email"], "profile": user["profile"]})
            if (method, path) == ("PATCH", "/api/profile"):
                return self.json(200, {"profile": commerce.update_profile(user, self.object_body())})
            if (method, path) == ("POST", "/api/chat"):
                return self.chat(user, token)
            if method == "GET" and (chat := re.fullmatch(r"/api/chat/([a-zA-Z0-9-]{1,64})", path)):
                return self.chat_history(user, chat[1])
            if (method, path) == ("GET", "/api/orders"):
                return self.json(200, {"orders": commerce.orders(user)})
            if tool := API_TOOLS.get((method, path)):
                args = self.object_body() if method == "POST" else {}
                return self.json(200, call_tool(commerce, user, tool, args))
            if method == "GET" and (menu := re.fullmatch(r"/api/restaurants/([^/]+)/menu", path)):
                return self.json(200, call_tool(commerce, user, "get_menu", {"restaurant_id": unquote(menu[1])}))
            if order := re.fullmatch(r"/api/orders/([a-fA-F0-9-]{36})(/events|/cancel)?", path):
                query = {"order_id": order[1]}
                if method == "GET" and order[2] == "/events":
                    return self.order_stream(user, token, order[1])
                if method == "POST" and order[2] == "/cancel":
                    return self.json(200, commerce.cancel(user, query))
                if method == "GET" and not order[2]:
                    return self.json(200, commerce.track(user, query))
            raise Problem("NOT_FOUND", "Endpoint not found.", 404)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Problem as error:
            if not self.streaming:
                self.close_connection = True
                headers = {"WWW-Authenticate": 'Bearer realm="twiggy"'} if error.status == 401 else None
                self.json(error.status, {"code": error.code, "message": str(error)}, headers)
        except Exception:
            LOGGER.exception("Request failed")
            if not self.streaming:
                self.close_connection = True
                self.json(500, {"code": "INTERNAL_ERROR", "message": "The request could not be completed."})

    do_GET = do_POST = do_PATCH = do_OPTIONS = do_DELETE = handle_route

def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    catalog = Catalog.load(os.environ.get("TWIGGY_DATA", ROOT / "data"))
    commerce = Commerce(catalog, os.environ.get("TWIGGY_DB", ROOT / "var" / "twiggy.sqlite"))
    address = os.environ.get("HOST", "0.0.0.0"), int(os.environ.get("PORT", "3001"))
    origins = (origin.strip() for origin in os.environ.get("ALLOWED_ORIGINS", "").split(",") if origin.strip())
    with App(address, commerce, os.environ.get("ENABLE_EVAL") != "false",
             os.environ.get("TRUST_PROXY") == "true", origins) as server:
        print(f"Twiggy Python listening on http://localhost:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass

if __name__ == "__main__":
    main()
