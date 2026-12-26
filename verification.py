"""Small HTTP client and isolated server used by the evals and regression suite."""
from contextlib import contextmanager
from datetime import datetime, timezone
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import json

from commerce import Commerce
from server import App

DINNER = datetime(2026, 12, 26, 14, tzinfo=timezone.utc).timestamp()

@contextmanager
def running(catalog, clock=lambda: DINNER, **options):
    commerce = Commerce(catalog, ":memory:", clock=clock, **options)
    with App(("127.0.0.1", 0), commerce) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield "http://127.0.0.1:" + str(server.server_port)
        finally:
            server.shutdown()
            worker.join(timeout=5)
            commerce.db.close()

def request(base, path, payload=None, token=None, headers=None):
    extras = {"Accept": "application/json, text/event-stream"}
    if token:
        extras["Authorization"] = "Bearer " + token
    data = None
    if payload is not None:
        extras["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    request = Request(base + path, data, extras | (headers or {}))
    try:
        with urlopen(request, timeout=18) as response:
            return response.status, response.read()
    except HTTPError as error:
        with error:
            return error.code, error.read()

def read_json(base, path, payload=None, token=None, headers=None):
    code, data = request(base, path, payload, token, headers)
    return code, json.loads(data) if data else None

def event_list(data):
    events = []
    for block in data.decode("utf-8").strip().split("\n\n"):
        lines = block.splitlines()
        if len(lines) == 2 and lines[0].startswith("event: ") and lines[1].startswith("data: "):
            events.append((lines[0][7:], json.loads(lines[1][6:])))
    return events
