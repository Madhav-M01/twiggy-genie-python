"""Exercise the real MCP Inspector CLI against an isolated Twiggy server."""
from pathlib import Path
from shutil import which
from subprocess import run
import json

from catalog import Catalog
from verification import read_json, running

ROOT = Path(__file__).resolve().parent
TOOLS = {
    "search_restaurants", "get_menu", "add_to_cart", "view_cart",
    "preview_order", "place_order", "track_order", "cancel_order",
}

def inspector(executable, base, token, era, method, tool=None, arguments=None, expected_exit=0):
    command = [
        executable, "--cli", base + "/mcp", "--transport", "http", "--protocol-era", era,
        "--method", method, "--format", "json", "--header", "Authorization: Bearer " + token,
    ]
    if tool:
        command.extend(["--tool-name", tool, "--tool-args-json", json.dumps(arguments or {})])
    completed = run(command, capture_output=True, text=True, encoding="utf-8", timeout=30)
    if completed.returncode != expected_exit:
        details = (completed.stderr + "\n" + completed.stdout).replace(token, "[test token]")
        raise RuntimeError(f"{era} {tool or method} exited {completed.returncode}, expected {expected_exit}\n{details}")
    return json.loads(completed.stdout)["result"] if expected_exit == 0 else None

def fresh_token(base):
    status, response = read_json(base, "/api/eval/token", {
        "city": "Bengaluru", "diet": "veg", "allergens": ["peanut"], "budget": 500,
    })
    assert status == 201, response
    return response["token"]

def main():
    executable = which("mcp-inspector")
    if not executable:
        raise SystemExit("Install the official MCP Inspector CLI before running this check.")
    with running(Catalog.load(ROOT / "data")) as base:
        for era in ("legacy", "modern"):
            token, other = fresh_token(base), fresh_token(base)
            options = (executable, base, token, era)
            registered = inspector(*options, "tools/list")
            assert {tool["name"] for tool in registered["tools"]} == TOOLS, registered

            def call(tool, args=None, expected_exit=0):
                result = inspector(*options, "tools/call", tool, args, expected_exit)
                return result["structuredContent"] if result else None

            dishes = call("search_restaurants", {"max_total": 300, "max_eta_minutes": 45})["dishes"]
            assert dishes, "No compatible Bengaluru dishes were found."
            dish_id = dishes[0]["dish_id"]
            call("add_to_cart", {"dish_id": dish_id, "max_total": 300})
            call("place_order", {"confirmation_id": "unissued-confirmation"}, expected_exit=5)
            preview = call("preview_order")
            assert 0 < preview["total"] <= 300, preview
            confirmation = {"confirmation_id": preview["confirmation_id"]}
            inspector(executable, base, other, era, "tools/call", "place_order", confirmation, expected_exit=5)
            order = call("place_order", confirmation)
            assert order["status"] == "PLACED" and order["total"] == preview["total"], order
            call("place_order", confirmation, expected_exit=5)
            assert call("track_order", {"order_id": order["order_id"]})["status"] == "PLACED", "Order was not tracked."
            assert not call("view_cart")["items"], "Cart was not cleared after checkout."
            print(f"MCP Inspector verified {era} tool discovery, user isolation, checkout, and tracking.")

if __name__ == "__main__":
    main()
