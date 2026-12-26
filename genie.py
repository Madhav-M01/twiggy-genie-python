"""Ordering dialogue built on the same tools as the remote MCP endpoint."""
import json
import os
import re
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from catalog import city_key, norm
from commerce import Problem, merge_constraints
from mcp import call_tool

YES = re.compile(r"(?:yes|yep|yeah|confirm(?: order)?|place (?:it|the order)|go ahead|haan|han|ha|हाँ|kar do)[.! ]*")
NO = re.compile(r"(?:no|not now|do not order|don't order|cancel checkout|nahi|nahin|नहीं)[.! ]*")
NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
           "ek": 1, "do": 2, "teen": 3, "char": 4, "paanch": 5}
KNOWN_ALLERGENS = {"peanut", "peanuts", "groundnut", "groundnuts", "moongfali", "tree nut", "tree nuts",
                   "nut", "nuts", "cashew", "almond", "walnut", "dairy", "milk", "lactose", "gluten", "wheat",
                   "egg", "eggs", "soy", "soya", "sesame", "shellfish", "seafood", "prawn", "prawns", "shrimp",
                   "fish", "mustard", "coconut", "onion", "garlic", "celery"}
LABELS = dict(search_restaurants="Search restaurants", get_menu="Check menu", add_to_cart="Update cart",
              view_cart="Read cart", preview_order="Review order", place_order="Place order",
              track_order="Track order", cancel_order="Cancel order")

def price(amount):
    return f"₹{amount:,.2f}".rstrip("0").rstrip(".")

def allergen_requests(message, allergen_names):
    names = "|".join(re.escape(name) for name in sorted(KNOWN_ALLERGENS | allergen_names, key=len, reverse=True))
    trigger = r"\b(?:no|without|exclude|avoid|hold|allergic\s+to|allerg(?:y|ies)\s*(?::|to)|can't (?:have|eat)|cannot (?:have|eat)|skip|bina)\s+"
    excluded = []
    for marker in re.finditer(trigger, message):
        tail = message[marker.end():]
        while match := re.match(rf"(?:the\s+)?({names})\b", tail):
            excluded.append(match[1])
            joiner = re.match(r"\s*(?:,\s*(?:and\s+)?|(?:and|or|aur)\s+)\s*", tail[match.end():])
            if not joiner:
                break
            tail = tail[match.end() + joiner.end():]
    excluded.extend(re.findall(rf"\b({names})[ -]?(?:free| allergy| mat dalo| nahi| nahin)\b", message))
    return list(dict.fromkeys(excluded))

def extract(text, catalog):
    protection, filters = {}, {}
    excluded = allergen_requests(text, catalog.allergens)
    if excluded:
        protection["exclude_allergens"] = excluded
    if re.search(r"\bjain\b", text):
        protection["diet"] = "jain"
    elif re.search(r"\beggetarian\b|\beggs? (?:are )?(?:okay|ok|fine|allowed)\b", text):
        protection["diet"] = "eggetarian"
    elif not re.search(r"\bnon[- ]?veg\b", text) and re.search(r"\b(?:veg|vegetarian|shakahari)\b", text):
        protection["diet"] = "veg"
    budget = r"(?:under|below|up to|upto|less than|within|max(?:imum)?(?: budget)?(?: of)?|budget(?: is| of|:)?|no more than|at most)"
    candidates = list(re.finditer(budget + r"\s*(?:₹|rs\.?|inr)?\s*(\d[\d,]*(?:\.\d{1,2})?)", text))
    marked = re.search(r"(?:₹|rs\.?\s*|inr\s*)(\d[\d,]*(?:\.\d{1,2})?)", text)
    for match in candidates + ([marked] if marked else []):
        if not re.match(r"\s*(?:minutes?|mins?|m\b|hours?|hrs?)", text[match.end():]):
            amount = float(match[1].replace(",", ""))
            if 0 < amount <= 100_000:
                protection["max_total"] = amount
                break
    delivery = re.search(r"\b(?:in|within|under|at most|less than|up to)\s*(\d{1,3})[\s-]*(minutes?|mins?|m\b|hours?|hrs?)", text)
    if delivery:
        minutes = int(delivery[1]) * (60 if delivery[2].startswith("h") else 1)
        if 0 < minutes <= 300:
            protection["max_eta_minutes"] = minutes
    if re.search(r"\b(?:not spicy|less spicy|mild|non[- ]spicy|kam teekha|kam tikha)\b", text):
        filters["max_spice_level"] = 1
    elif re.search(r"\b(?:very spicy|extra spicy|very hot)\b", text):
        filters["min_spice_level"] = 4
    elif re.search(r"\b(?:spicy|teekha|tikha)\b", text):
        filters["min_spice_level"] = 3
    rating = re.search(r"\b(?:rated|rating(?: of| above)?|at least)\s*([1-5](?:\.\d)?)\s*(?:stars?|rating|\+)", text)
    if rating and float(rating[1]) <= 5:
        filters["min_rating"] = float(rating[1])
    if re.search(r"\b(?:cheapest|least expensive|lowest price)\b", text):
        filters["sort"] = "price"
    if re.search(r"\b(?:quickest|fastest|jaldi|asap)\b", text):
        filters["sort"] = "eta"
    for cuisine in catalog.cuisines:
        label = norm(cuisine)
        if re.search(r"\b" + ("desserts?" if label == "desserts" else re.escape(label)) + r"\b", text):
            filters["cuisine"] = cuisine
            break
    return protection, filters

def references(text, catalog, city):
    text = re.sub(r"\bbiryanis\b", "biryani", text)
    result = {}
    restaurants = [restaurant["name"] for restaurant in catalog.restaurants.values()
                   if city_key(restaurant["city"]) == city_key(city) and norm(restaurant["name"]) in text]
    requested = re.search(r"\b(?:order|get(?: me)?|add something)\s+from\s+([^,.;!?]{2,80})(?:[,.;!?]|$)", text)
    if restaurants or requested:
        result["restaurant_name"] = max(restaurants, key=len) if restaurants else requested[1].strip()
    names = {norm(dish["name"]) for dish in catalog.dishes.values()}
    exact = [name for name in names if len(name) >= 3 and name in text and re.search(r"\b" + re.escape(name) + r"\b", text)]
    partial = re.search(r"\b(biryani|paneer|dosa|idli|burger|pizza|noodles|momos|thali|sandwich|samosa|dal|pasta|lassi|kebab|cake|rolls?|paratha|chaat|chole|khichdi|rice|vada pav)\b", text)
    if exact or partial:
        result["dish_query"] = max(exact, key=lambda name: (len(name), name)) if exact else partial[1]
    return result

def interpret_with_model(message, prior):
    base, key, model = (os.environ.get(name) for name in ("GENIE_MODEL_BASE_URL", "GENIE_MODEL_API_KEY", "GENIE_MODEL"))
    if not all((base, key, model)):
        return {}, 0
    endpoint = urlsplit(base)
    if endpoint.scheme != "https" and endpoint.hostname not in ("127.0.0.1", "localhost"):
        return {}, None
    request = Request(base.rstrip("/") + "/chat/completions", method="POST",
                      headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                      data=json.dumps({"model": model, "temperature": 0, "response_format": {"type": "json_object"},
                                       "messages": [
          {"role": "system", "content": "Interpret order requests in English or Hinglish. Return a JSON object with action (order, suggest, other), dish and cuisine. Return a dish or cuisine only if the user named it. Never place orders or claim they were placed."},
          {"role": "user", "content": json.dumps({"latest": message, "previous_request": prior})}
        ]}).encode())
    try:
        with urlopen(request, timeout=8) as response:
            result = json.load(response)
        interpreted = json.loads(result["choices"][0]["message"]["content"])
        context = norm(message + " " + (prior or ""))
        fields = {field: value for field in ("dish", "cuisine") if isinstance(value := interpreted.get(field), str)
                  and 0 < len(value) <= 80 and norm(value) in context}
        fields["action"] = interpreted.get("action")
        cost = result.get("usage", {}).get("cost")
        return fields, cost if isinstance(cost, (float, int)) else None
    except (OSError, ValueError, TypeError, IndexError, KeyError, AttributeError):
        return {}, None

def target_line(items, text):
    if len(items) == 1:
        return items[0]
    terms = set(re.findall(r"\b\w{4,}\b", text)) - {"make", "swap", "replace", "remove", "spicy", "less", "something", "please", "that"}
    found = [item for item in items if norm(item["name"]) in text or set(norm(item["name"]).split()) & terms]
    return found[0] if len(found) == 1 else None

class Genie:
    def __init__(self, commerce, user, state, emit):
        self.commerce, self.user, self.state, self.emit = commerce, user, state, emit
        self.calls, self.cost = 0, 0

    def tool(self, name, args=None):
        self.calls += 1
        label = LABELS[name]
        self.emit("tool", {"name": name, "label": label, "status": "running"})
        try:
            result = call_tool(self.commerce, self.user, name, args)
        except Problem as error:
            self.emit("tool", {"name": name, "label": label, "status": "error", "code": error.code})
            raise
        event = {"name": name, "label": label, "status": "done"}
        if "dishes" in result:
            event["count"] = len(result["dishes"])
        self.emit("tool", event)
        if name in ("view_cart", "add_to_cart"):
            self.emit("cart", result)
        return result

    def reply(self, text, choices=()):
        return {"reply": text, "choices": list(choices), "metrics": {"tool_calls": self.calls, "cost_usd": self.cost}}

    def review(self):
        snapshot = self.tool("preview_order", self.state.get("constraints"))
        self.state["pending"] = {key: snapshot[key] for key in
                                 ("confirmation_id", "total", "requires_extra_confirmation", "exceeds_default_budget")}
        self.emit("preview", {key: snapshot[key] for key in ("items", "eta_minutes", "total")})
        lines = [f"{item['quantity']} × {item['name']} ({price(item['line_total'])})" for item in snapshot["items"]]
        lines.append("Total: " + price(snapshot["total"]) + ".")
        if snapshot["eta_minutes"] is not None:
            lines.append(f"Estimated delivery: {snapshot['eta_minutes']} min.")
        if snapshot["exceeds_default_budget"]:
            lines.append("This is above your " + price(snapshot["default_budget"]) + " default budget.")
        return self.reply("\n".join(lines + ["Place this order?"]), ("Yes", "Not now"))

    def confirm(self):
        pending = self.state.get("pending")
        if not pending:
            return self.reply("There’s no order waiting for approval. Ask me to review your cart first.")
        if pending["requires_extra_confirmation"] and not pending.get("asked_again"):
            pending["asked_again"] = True
            return self.reply("This totals " + price(pending["total"]) +
                              ", which exceeds ₹2,000. Please confirm you want to spend that amount.", ("Yes", "Not now"))
        self.state.pop("pending")
        order = self.tool("place_order", {"confirmation_id": pending["confirmation_id"],
                                        "confirm_high_value": pending.get("asked_again", False),
                                        "confirm_over_budget": pending["exceeds_default_budget"]})
        self.state.clear()
        self.tool("view_cart")
        self.emit("order", order)
        return self.reply("Order placed for " + price(order["total"]) + ". I’ll show delivery updates here.")

    def edit(self, text, quantity, filters):
        cart = self.tool("view_cart")
        if not cart["items"]:
            return self.reply("Your cart is empty. Which dish would you like to add?")
        line = target_line(cart["items"], text)
        if line is None:
            return self.reply("Which dish in your cart should I change?")
        args = self.state["constraints"] | {"dish_id": line["dish_id"], "expected_revision": cart["revision"]}
        if re.search(r"\bremove\b", text):
            updated = self.tool("add_to_cart", args | {"action": "remove"})
            return self.review() if updated["items"] else self.reply("I removed " + line["name"] + ". Your cart is empty.")
        if re.search(r"\b(?:swap|replace)\b", text):
            pieces = re.split(r"\s(?:for|with|to)\s", text, maxsplit=1)
            target = references(pieces[-1] if len(pieces) > 1 else "", self.commerce.catalog, self.user["profile"]["city"])
            args_menu = self.state["constraints"] | filters | {"restaurant_id": line["restaurant_id"]}
            if "dish_query" in target:
                args_menu["dish_query"] = target["dish_query"]
            if "less spicy" in text:
                args_menu["max_spice_level"] = max(0, line["spice_level"] - 1)
            menu = self.tool("get_menu", args_menu)
            replacement = next((item for item in menu["dishes"] if item["dish_id"] != line["dish_id"]), None)
            if not replacement or not menu["is_open"]:
                return self.reply("I couldn’t find a suitable replacement at " + line["restaurant_name"] + ". Which other dish should I look for?")
            self.tool("add_to_cart", args | {"action": "replace", "dish_id": replacement["dish_id"],
                                          "replace_dish_id": line["dish_id"], "quantity": line["quantity"]})
        else:
            if not quantity:
                return self.reply("How many portions of " + line["name"] + " would you like?")
            self.tool("add_to_cart", args | {"action": "set", "quantity": quantity})
        return self.review()

    def respond(self, message):
        text = norm(message).replace("’", "'")
        try:
            return self.turn(text, message)
        except Problem as error:
            detail = " Ask me to review your cart again." if error.code in ("INVALID_CONFIRMATION", "CART_CHANGED") else ""
            return self.reply(str(error) + detail)

    def turn(self, text, message):
        if YES.fullmatch(text):
            return self.confirm()
        if NO.fullmatch(text):
            self.state.pop("pending", None)
            return self.reply("Your items are still in your cart.")
        self.state.pop("pending", None)
        order_id = re.search(r"\b[0-9a-f-]{36}\b", text)
        order_arg = {"order_id": order_id[0]} if order_id else {}
        if re.search(r"\bcancel.*\border\b", text):
            order = self.tool("cancel_order", order_arg)
            self.emit("order", order)
            return self.reply("Your order is cancelled.")
        if re.search(r"\btrack\b|\b(?:status|where.+)\b.*\border\b|\border status\b", text):
            order = self.tool("track_order", order_arg)
            self.emit("order", order)
            return self.reply("Your order is " + order["status"].lower().replace("_", " ") + ".")
        if re.search(r"\b(?:empty|clear)\b.*\bcart\b", text):
            self.tool("add_to_cart", {"action": "clear"})
            self.state.clear()
            return self.reply("I emptied your cart.")
        if re.search(r"\b(?:view|show|what.s in|open)\b.*\bcart\b", text):
            cart = self.tool("view_cart")
            return self.reply("Your cart totals " + price(cart["total"]) + "." if cart["items"] else "Your cart is empty.")
        if re.fullmatch(r"(?:checkout|check out|review(?: my| the)? (?:cart|order)|preview(?: my| the)? order|place (?:my|the) order)[.!]?", text):
            return self.review()
        quantity = None
        measure = re.search(r"\b(?:make (?:it|that)|quantity(?: to| of)?|set(?: it)? to|add|order|give me|for)\s+(\d{1,2}|one|two|three|four|five|six|ek|do|teen|char|paanch)\b", text)
        if measure:
            quantity = int(measure[1]) if measure[1].isdecimal() else NUMBERS[measure[1]]
        if quantity is not None and not 1 <= quantity <= 50:
            return self.reply("How many portions from 1 to 50 would you like?")
        protection, filters = extract(text, self.commerce.catalog)
        if re.search(r"\ballerg(?:ic|y)\b", text) and "exclude_allergens" not in protection:
            return self.reply("Which ingredient should I exclude?")
        limits = merge_constraints(self.state.get("constraints", {}), protection)
        self.state["constraints"] = limits
        if re.search(r"\b(?:make it|make that|set it|quantity|remove|swap|replace)\b", text):
            return self.edit(text, quantity, filters)
        if re.search(r"\b(?:usual|reorder|same as last time)\b", text):
            prior = self.tool("track_order")
            if len(prior["items"]) != 1:
                return self.reply("Which dish from your last order would you like?")
            item = prior["items"][0]
            self.tool("add_to_cart", limits | {"dish_id": item["dish_id"], "quantity": quantity or item["quantity"]})
            return self.review()
        for option in self.state.get("options", []):
            selected = (f"add {option['name']} from {option['restaurant_name']}", option["name"])
            if text in map(norm, selected):
                self.tool("add_to_cart", limits | {"dish_id": option["dish_id"], "quantity": quantity or 1})
                return self.review()
        location = self.user["profile"]["city"]
        named = references(text, self.commerce.catalog, location)
        wants_order = bool(re.search(r"\b(?:order|add|buy|get me|i want|i'll have|chahiye|mangwa|mangao|de do|kar do)\b", text)
                           or ("dish_query" in named and (quantity or re.search(r"\bplease\b", text))))
        if not (named or protection or filters) and text not in ("hi", "hey", "hello", "namaste", "help"):
            interpreted, self.cost = interpret_with_model(message, self.state.get("last_message"))
            if interpreted.get("dish"):
                named["dish_query"] = interpreted["dish"]
            if interpreted.get("cuisine"):
                filters["cuisine"] = interpreted["cuisine"]
            wants_order = wants_order or interpreted.get("action") == "order"
        self.state["last_message"] = message
        awaiting = self.state.pop("awaiting", False)
        search = (self.state.get("search", {}) if awaiting else {}) | filters | named
        if not (search or limits):
            self.state.update(awaiting=True, wants_order=wants_order, search=search)
            return self.reply("What dish or cuisine are you craving?", ("Spicy vegetarian under ₹300", "Jain meals", "Fastest biryani"))
        wants_order = bool(wants_order or (awaiting and self.state.get("wants_order")))
        portions = quantity or 1
        maximum = limits.get("max_total")
        if maximum is None and not (wants_order and (named.get("dish_query") or quantity)):
            maximum = self.user["profile"]["budget"]
        guard = {"max_price": maximum / portions} if maximum is not None else {}
        results = self.tool("search_restaurants", limits | search | guard | {"limit": 10})
        choices = results["dishes"][:3]
        if not choices:
            if search.get("restaurant_name"):
                return self.reply("I couldn’t find an open match for " + search["restaurant_name"] + " in " + location +
                                  ". Which restaurant should I try instead?")
            label = search.get("dish_query") or search.get("cuisine") or "a matching dish"
            budget = " within " + price(maximum) if maximum is not None else ""
            return self.reply("I couldn’t find " + label + budget +
                              " that meets your requirements. Which other dish or cuisine should I try?")
        self.state["options"] = choices
        if wants_order:
            self.tool("add_to_cart", limits | {"dish_id": choices[0]["dish_id"], "quantity": portions})
            return self.review()
        self.emit("recommendations", {"items": choices})
        summary = [f"{item['name']} from {item['restaurant_name']} · {price(item['price'])}" +
                   (f" · {item['eta_minutes']} min" if item["eta_minutes"] is not None else "") for item in choices]
        return self.reply("\n".join(summary + ["Which one would you like?"]),
                          (f"Add {item['name']} from {item['restaurant_name']}" for item in choices))
