"""Typed tool registry and stateless Streamable HTTP JSON-RPC payloads."""
import json

from catalog import DIETS
from commerce import Problem, is_number, require

LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26")
MODERN = "2026-07-28"
PROTOCOL_KEY = "io.modelcontextprotocol/protocolVersion"
SERVER = {"name": "twiggy-python", "version": "1.0.0"}
INSTRUCTIONS = "Respect the user's diet, allergens, and budget. Show the preview and obtain approval before placing an order."

BOOL = {"type": "boolean"}
NUMBER = {"type": "number"}
INT = {"type": "integer"}
STRING = {"type": "string"}
def text(length=180):
    return STRING | {"minLength": 1, "maxLength": length}

def number(low, high, integer=False):
    return (INT if integer else NUMBER) | {"minimum": low, "maximum": high}

def choice(*values):
    return STRING | {"enum": list(values)}

def array(items, limit=None):
    return {"type": "array", "items": items} | ({"maxItems": limit} if limit else {})

def obj(properties, required=None):
    return {"type": "object", "properties": properties, "required": list(properties if required is None else required),
            "additionalProperties": False}

def nullable(schema):
    return {"anyOf": [schema, {"type": "null"}]}

CONSTRAINTS = {"diet": choice(*DIETS), "exclude_allergens": array(text(80), 40), "max_total": number(.01, 100_000),
               "max_eta_minutes": number(1, 300, True)}
FILTERS = CONSTRAINTS | {"query": text(), "dish_query": text(), "cuisine": text(), "veg": BOOL, "jain_friendly": BOOL,
                         "max_price": number(.01, 100_000), "min_rating": number(0, 5), "min_spice_level": number(0, 5, True),
                         "max_spice_level": number(0, 5, True), "sort": choice("price", "eta", "rating", "recommended"),
                         "limit": number(1, 60, True)}
DISH = {"dish_id": text(), "restaurant_id": text(), "name": text(), "restaurant_name": text(), "cuisines": array(text()),
        "price": NUMBER, "vegetarian": BOOL, "jain_friendly": BOOL, "egg_only": BOOL,
        "allergens": array(text()), "allergen_data_known": BOOL, "spice_level": INT,
        "rating": NUMBER, "prep_minutes": INT, "eta_minutes": nullable(INT)}
RESTAURANT = {"id": text(), "restaurant_id": text(), "name": text(), "city": text(), "cuisines": array(text()),
              "is_open": BOOL, "rating": NUMBER, "matching_dishes": array(obj(DISH))}
CART = {"items": array(obj(DISH | {"quantity": INT, "line_total": NUMBER})), "total": NUMBER,
        "revision": INT, "currency": choice("INR"), "eta_minutes": nullable(INT), "default_budget": NUMBER,
        "exceeds_default_budget": BOOL, "requires_extra_confirmation": BOOL}
ORDER = CART | {"order_id": text(), "status": text(), "placed_at": text(), "delivery_address": text(350),
                "city": text(), "history": array(obj({"status": text(), "at": text()}))}
ORDER_ID = {"order_id": text()}
TOOLS = {}

def register(name, handler, description, inputs, output, *, required=(), read=False, destructive=False):
    annotations = {"readOnlyHint": read, "openWorldHint": False}
    if not read:
        annotations.update(destructiveHint=destructive, idempotentHint=False)
    TOOLS[name] = (handler, {"name": name, "description": description, "inputSchema": obj(inputs, required),
                              "outputSchema": obj(output), "annotations": annotations})

register("search_restaurants", "search", "Find open restaurants and compatible dishes. Always pass any user-requested budget or ETA. Prices are in INR.",
         FILTERS | {"city": text(), "restaurant_name": text(), "open_only": BOOL},
         {"restaurants": array(obj(RESTAURANT)), "dishes": array(obj(DISH))}, read=True)
register("get_menu", "menu", "Read a restaurant menu filtered by user preferences. Closed restaurants can be browsed.",
         FILTERS | {"restaurant_id": text()}, {"restaurant_id": text(), "name": text(), "is_open": BOOL, "dishes": array(obj(DISH))},
         required=("restaurant_id",), read=True)
register("add_to_cart", "edit", "Add or edit items. Use add_many with items to add several dishes atomically. Cart edits do not place orders.",
         CONSTRAINTS | {"action": choice("add", "add_many", "set", "remove", "replace", "clear"), "dish_id": text(),
                        "items": array(obj({"dish_id": text(), "quantity": number(1, 50, True)}, ("dish_id",)), 8),
                        "replace_dish_id": text(), "quantity": number(1, 50, True), "expected_revision": number(0, 2**53 - 1, True)},
         CART, destructive=True)
register("view_cart", "cart", "Read your cart, price and ETA.", {}, CART, read=True)
register("preview_order", "preview", "Review your cart before ordering. Show the exact total and ask the user to approve. Ask again above ₹2,000.",
         CONSTRAINTS, CART | {"confirmation_id": text(), "expires_at": text(), "message": text()})
register("place_order", "place", "Place an approved order using the unexpired confirmation ID. Set the relevant extra approval flags only after user consent.",
         {"confirmation_id": text(), "confirm_high_value": BOOL, "confirm_over_budget": BOOL}, ORDER,
         required=("confirmation_id",), destructive=True)
register("track_order", "track", "Read order status and history. Omit order_id to track your latest order.", ORDER_ID, ORDER, read=True)
register("cancel_order", "cancel", "Cancel your order before preparation after the user asks to cancel.", ORDER_ID, ORDER, destructive=True)

ALIASES = {"restaurantId": "restaurant_id", "dishId": "dish_id", "itemId": "dish_id", "item_id": "dish_id",
           "orderId": "order_id", "confirmationId": "confirmation_id", "confirmHighValue": "confirm_high_value",
           "confirmOverBudget": "confirm_over_budget", "maxPrice": "max_price", "maxTotal": "max_total",
           "maxEtaMinutes": "max_eta_minutes", "max_eta": "max_eta_minutes", "max_delivery_minutes": "max_eta_minutes",
           "budget": "max_total", "max_budget": "max_total", "minRating": "min_rating", "openOnly": "open_only",
           "vegetarian": "veg", "is_veg": "veg", "qty": "quantity", "allergens": "exclude_allergens",
           "excludeAllergens": "exclude_allergens", "restaurantName": "restaurant_name", "dish_name": "dish_query", "q": "query"}

def validate(value, schema, name):
    kind = schema["type"]
    if kind == "string":
        valid = isinstance(value, str) and bool(value.strip()) and schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", 1000)
        valid = valid and ("enum" not in schema or value in schema["enum"])
    elif kind == "boolean":
        valid = type(value) is bool
    elif kind in ("integer", "number"):
        valid = (type(value) is int if kind == "integer" else is_number(value))
        valid = valid and schema["minimum"] <= value <= schema["maximum"]
    elif kind == "array":
        valid = isinstance(value, list) and len(value) <= schema.get("maxItems", 40)
        if valid:
            for item in value:
                validate(item, schema["items"], name)
    else:
        valid = isinstance(value, dict) and set(schema["required"]) <= value.keys() <= schema["properties"].keys()
        if valid:
            for key, item in value.items():
                validate(item, schema["properties"][key], name + "." + key)
    require(valid, "INVALID_ARGUMENT", name + " has an invalid type or value.")

def call_tool(commerce, user, name, arguments=None):
    require(name in TOOLS, "TOOL_NOT_FOUND", "Unknown tool.", 404)
    args = {} if arguments is None else arguments
    require(isinstance(args, dict), "INVALID_ARGUMENT", "Tool arguments must be an object.")
    handler, spec = TOOLS[name]
    inputs = spec["inputSchema"]
    mapped = {}
    for original, value in args.items():
        key = ALIASES.get(original, original)
        require(key in inputs["properties"], "INVALID_ARGUMENT", "Unexpected argument " + key + ".")
        require(key not in mapped, "INVALID_ARGUMENT", "Argument " + key + " was supplied twice.")
        validate(value, inputs["properties"][key], key)
        mapped[key] = value
    for key in inputs["required"]:
        require(key in mapped, "MISSING_ARGUMENT", key + " is required.")
    if name == "add_to_cart":
        action = mapped.get("action", "add")
        if action == "add_many":
            require(mapped.get("items"), "MISSING_ARGUMENT", "items is required for add_many.")
            require(not ({"dish_id", "quantity", "replace_dish_id"} & mapped.keys()), "INVALID_ARGUMENT",
                    "Provide dish IDs and quantities inside items for add_many.")
        else:
            require("items" not in mapped, "INVALID_ARGUMENT", "Use add_many to supply items.")
            if action != "clear":
                require("dish_id" in mapped, "MISSING_ARGUMENT", "dish_id is required.")
            if action == "replace":
                require("replace_dish_id" in mapped, "MISSING_ARGUMENT", "replace_dish_id is required.")
    return getattr(commerce, handler)(user, mapped)

def rpc_error(request_id, code, message, data=None):
    detail = {"code": code, "message": message}
    return {"jsonrpc": "2.0", "id": request_id, "error": detail | ({"data": data} if data else {})}

def rpc(commerce, user, message, headers):
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return 400, rpc_error(None, -32600, "Invalid Request")
    method, request_id, params = message["method"], message.get("id"), message.get("params", {})
    if "id" not in message:
        return 202, None
    if type(request_id) not in (int, str) or not isinstance(params, dict):
        return 400, rpc_error(None, -32600, "Invalid Request")
    meta = params.get("_meta")
    version = meta.get(PROTOCOL_KEY) if isinstance(meta, dict) else None
    modern = method == "server/discover" or version is not None or headers.get("MCP-Protocol-Version") == MODERN
    if modern:
        if method != "server/discover" and version != MODERN:
            return 400, rpc_error(request_id, -32022, "Unsupported protocol version", {"supportedVersions": [MODERN]})
        if method != "server/discover" and headers.get("MCP-Protocol-Version") != version:
            return 400, rpc_error(request_id, -32020, "Protocol version header mismatch")
        if headers.get("Mcp-Method") not in (None if method == "server/discover" else method, method) or (
                method == "tools/call" and headers.get("Mcp-Name") != params.get("name")):
            return 400, rpc_error(request_id, -32020, "MCP request header mismatch")
    elif headers.get("MCP-Protocol-Version") not in (None, *LEGACY):
        return 400, rpc_error(request_id, -32600, "Unsupported MCP protocol version")
    hints = {"ttlMs": 0, "cacheScope": "private"} if modern else {}
    if method == "server/discover":
        result = {"supportedVersions": [MODERN], "capabilities": {"tools": {}}, "instructions": INSTRUCTIONS} | hints
    elif method == "initialize" and not modern:
        requested = params.get("protocolVersion")
        result = {"protocolVersion": requested if requested in LEGACY else LEGACY[0], "capabilities": {"tools": {}},
                  "serverInfo": SERVER, "instructions": INSTRUCTIONS}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [spec for _, spec in TOOLS.values()]} | hints
    elif method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or name not in TOOLS:
            return 200, rpc_error(request_id, -32602, "Unknown tool")
        try:
            answer = call_tool(commerce, user, name, params.get("arguments"))
        except Problem as problem:
            result = {"isError": True, "content": [{"type": "text", "text": json.dumps({"code": problem.code, "message": str(problem)})}]}
        else:
            result = {"structuredContent": answer, "content": [{"type": "text", "text": json.dumps(answer, ensure_ascii=False)}]}
    else:
        return 200, rpc_error(request_id, -32601, "Method not found")
    if modern:
        result |= {"resultType": "complete", "_meta": {"io.modelcontextprotocol/serverInfo": SERVER}}
    return 200, {"jsonrpc": "2.0", "id": request_id, "result": result}
