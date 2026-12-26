"""Ordering dialogue built on the same tools as the remote MCP endpoint."""
import json
import os
import re
from datetime import datetime
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from catalog import city_key, norm, paise
from commerce import Problem, merge_constraints
from mcp import call_tool

YES = re.compile(r"(?:yes|yep|yeah|confirm(?: order)?|place (?:it|the order)|go ahead|haan|han|ha|हाँ|kar do)(?:[, ]+(?:please|go ahead|place it|confirm))?[.! ]*")
NO = re.compile(r"(?:no|not now|(?:do not|don't) (?:order|place (?:it|the order))|cancel checkout|nahi|nahin|नहीं)[.! ]*")
ORDER_REQUEST = re.compile(r"\b(?:order|add|buy|get me|i want|i'll have|chahiye|mangwa|mangao|de do|kar do)\b")
NO_MUTATION = re.compile(r"\b(?:don't|do not|never|no need to|wait to)\s+(?:order|add|buy|place|cancel|remove|clear|swap|replace)\b|\b(?:just|only)\s+(?:show|find|suggest|browse|look)\b")
EDIT_ACTION = re.compile(r"\b(?:make (?:it|that)|set (?:it|that)|quantity|remove|swap|replace|change (?:it|that))\b")
QUANTITY = r"(\d{1,3}|one|two|three|four|five|six|ek|do|teen|char|paanch)\b(?![ -]*(?:hours?|hrs?|minutes?|mins?|rupees?)\b)"
ORDINAL = {"first": 0, "second": 1, "third": 2}
NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
           "ek": 1, "do": 2, "teen": 3, "char": 4, "paanch": 5}
KNOWN_ALLERGENS = {"peanut", "peanuts", "peanut oil", "groundnut", "groundnuts", "groundnut oil", "moongfali", "tree nut", "tree nuts",
                   "tree-nut", "tree-nuts", "tree_nut", "tree_nuts",
                   "nut", "nuts", "cashew", "almond", "walnut", "dairy", "milk", "lactose", "gluten", "wheat",
                   "egg", "eggs", "soy", "soya", "sesame", "shellfish", "seafood", "prawn", "prawns", "shrimp",
                   "fish", "mustard", "coconut", "onion", "garlic", "celery"}
LABELS = dict(search_restaurants="Search restaurants", get_menu="Check menu", add_to_cart="Update cart",
              view_cart="Read cart", preview_order="Review order", place_order="Place order",
              track_order="Track order", cancel_order="Cancel order")

def price(amount):
    return f"₹{amount:,.2f}".rstrip("0").rstrip(".")

def portions(text, bare=False):
    if bare and (match := re.fullmatch(r"(?:please\s+)?"+ QUANTITY + r"(?:\s+portions?)?[.! ]*", text)):
        return int(match[1]) if match[1].isdecimal() else NUMBERS[match[1]]
    match = re.search(r"(?:^|\b(?:make (?:it|that)|change (?:it|that) to|quantity(?: to| of)?|set(?: it)? to|add|order|give me|for)\s+)" + QUANTITY, text)
    return (int(match[1]) if match[1].isdecimal() else NUMBERS[match[1]]) if match else None

def allergen_requests(message, allergen_names):
    names = "|".join(re.escape(name) for name in sorted(KNOWN_ALLERGENS | allergen_names, key=lambda name: (-len(name), name)))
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
    elif re.search(r"\b(?:no|avoid|without)\s+(?:meat|non[- ]?veg)\b", text) or (
            not re.search(r"\bnon[- ]?veg(?:etarian)?\b", text) and re.search(r"\b(?:veg|vegetarian|shakahari)\b", text)):
        protection["diet"] = "veg"
    elif re.search(r"\bnon[- ]?veg(?:etarian)?\b", text):
        filters["veg"] = False
    budget = r"(?:under|below|up to|upto|less than|within|max(?:imum)?(?: budget)?(?: of)?|budget(?: is| of|:)?|no more than|at most)"
    candidates = list(re.finditer(budget + r"\s*(?:₹|rs\.?|inr)?\s*(\d[\d,]*(?:\.\d{1,2})?)", text))
    marked = re.search(r"(?:₹|rs\.?\s*|inr\s*)\s*(\d[\d,]*(?:\.\d{1,2})?)|(\d[\d,]*(?:\.\d{1,2})?)\s+rupees?\b", text)
    for match in candidates + ([marked] if marked else []):
        if not re.match(r"\s*(?:minutes?|mins?|m\b|hours?|hrs?)", text[match.end():]):
            amount = float(next(group for group in match.groups() if group).replace(",", ""))
            if 0 < amount <= 100_000:
                protection["max_total"] = amount
                break
    delivery = re.search(r"\b(?:in|within|under|at most|less than|up to|no more than)\s*(\d{1,3})[\s-]*(minutes?|mins?|m\b|hours?|hrs?)", text)
    if delivery:
        minutes = int(delivery[1]) * (60 if delivery[2].startswith("h") else 1)
        if 0 < minutes <= 300:
            protection["max_eta_minutes"] = minutes
    if re.search(r"\b(?:in|within|under)\s+(?:half an hour|half hour)\b", text):
        protection["max_eta_minutes"] = min(protection.get("max_eta_minutes", 30), 30)
    if after := re.search(r"\b(\d{1,3})\s*(?:minutes?|mins?)\s+(?:ke\s+)?(?:andar|mein|me)\b", text):
        minutes = int(after[1])
        if 0 < minutes <= 300:
            protection["max_eta_minutes"] = min(protection.get("max_eta_minutes", minutes), minutes)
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
    singular = {"biryanis": "biryani", "dosas": "dosa", "idlis": "idli", "burgers": "burger",
                "pizzas": "pizza", "thalis": "thali", "samosas": "samosa", "sandwiches": "sandwich"}
    text = re.sub(r"\b(?:" + "|".join(singular) + r")\b", lambda match: singular[match[0]], text)
    result = {}
    restaurants = [restaurant["name"] for restaurant in catalog.restaurants.values()
                   if city_key(restaurant["city"]) == city_key(city) and norm(restaurant["name"]) in text]
    requested = re.search(r"\b(?:order|get(?: me)?|add something)\s+from\s+([^,.;!?]{2,80})(?:[,.;!?]|$)", text)
    if restaurants or requested:
        result["restaurant_name"] = max(restaurants, key=len) if restaurants else requested[1].strip()
    names = {norm(dish["name"]) for dish in catalog.dishes.values()}
    exact = [name for name in names if len(name) >= 3 and name in text and re.search(r"\b" + re.escape(name) + r"\b", text)]
    qualified = re.search(r"\b(?:chicken|mutton|beef|fish|prawn|paneer|egg|mushroom|cheese|aloo|masala)"
                          r"\s+(?:biryani|curry|burger|pizza|noodles|momos|dosa|roll|sandwich|paratha|kebab|rice)\b", text)
    partial = re.search(r"\b(biryani|paneer|dosa|idli|burger|pizza|noodles|momos|thali|sandwich|samosa|dal|pasta|lassi|kebab|cake|rolls?|paratha|chaat|chole|khichdi|rice|vada pav)\b", text)
    if exact or partial:
        result["dish_query"] = max(exact, key=lambda name: (len(name), name)) if exact else qualified[0] if qualified else partial[1]
    elif qualified:
        result["dish_query"] = qualified[0]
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
    exact = [line for line in items if norm(line["name"]) in text]
    if len(exact) == 1:
        return exact[0]
    terms = set(re.findall(r"\b[a-z]{3,}\b", text)) - {
        "make", "set", "change", "quantity", "swap", "replace", "remove", "something", "one", "please",
        "that", "the", "this", "portion", "portions", "from", "cart", "for", *NUMBERS,
    }
    found = [line for line in items if terms and terms <= set(re.findall(r"\b[a-z]{3,}\b", norm(line["name"])))]
    if len(found) == 1:
        return found[0]
    return items[0] if len(items) == 1 and not terms else None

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
                                 ("confirmation_id", "total", "requires_extra_confirmation", "exceeds_default_budget",
                                  "revision", "expires_at")}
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

    def edit(self, text, quantity, filters, selection=None, expected=None):
        cart = self.tool("view_cart")
        if expected is not None and expected != cart["revision"]:
            return self.reply("Your cart changed while we were choosing a dish. Which item should I update now?")
        if not cart["items"]:
            return self.reply("Your cart is empty. Which dish would you like to add?")
        source, *destination = re.split(r"\s(?:for|with|to)\s", text, maxsplit=1) if re.search(r"\b(?:swap|replace)\b", text) else [text]
        line = target_line(cart["items"], selection or source)
        if line is None:
            self.state["edit_question"] = {"text": text, "quantity": quantity, "filters": filters, "revision": cart["revision"]}
            return self.reply("Which dish in your cart should I change?", (item["name"] for item in cart["items"]))
        self.state.pop("edit_question", None)
        args = self.state["constraints"] | {"dish_id": line["dish_id"], "expected_revision": cart["revision"]}
        if re.search(r"\bremove\b", text):
            updated = self.tool("add_to_cart", args | {"action": "remove"})
            if updated["items"]:
                return self.review()
            self.state.clear()
            return self.reply("I removed " + line["name"] + ". Your cart is empty.")
        if re.search(r"\b(?:swap|replace)\b", text):
            target = references(destination[0] if destination else "", self.commerce.catalog, self.user["profile"]["city"])
            args_menu = self.state["constraints"] | filters | {"restaurant_id": line["restaurant_id"]}
            if "dish_query" in target:
                args_menu["dish_query"] = target["dish_query"]
            if "less spicy" in text:
                args_menu["max_spice_level"] = max(0, line["spice_level"] - 1)
            if "max_total" in args:
                remaining = paise(args["max_total"]) - paise(cart["total"]) + paise(line["line_total"])
                if remaining <= 0:
                    return self.reply("The other items already use this order’s budget. Which item would you like to change?")
                args_menu["max_price"] = min(args_menu.get("max_price", 100000), remaining / (100 * line["quantity"]))
            menu = self.tool("get_menu", args_menu)
            replacement = next((item for item in menu["dishes"] if item["dish_id"] != line["dish_id"]), None)
            if not replacement or not menu["is_open"]:
                return self.reply("I couldn’t find a suitable replacement at " + line["restaurant_name"] + ". Which other dish should I look for?")
            self.tool("add_to_cart", args | {"action": "replace", "dish_id": replacement["dish_id"],
                                           "replace_dish_id": line["dish_id"], "quantity": line["quantity"]})
        else:
            if quantity is None:
                self.state["edit_question"] = {"text": text, "selection": line["name"], "filters": filters,
                                               "revision": cart["revision"]}
                return self.reply("How many portions of " + line["name"] + " would you like?")
            self.tool("add_to_cart", args | {"action": "set", "quantity": quantity})
        return self.review()

    def cart_details(self):
        cart = self.tool("view_cart")
        if not cart["items"]:
            self.state.pop("pending", None)
            return self.reply("Your cart is empty.")
        lines = [f"{item['quantity']} × {item['name']} ({price(item['line_total'])})" for item in cart["items"]]
        lines.append("Total: " + price(cart["total"]) + ".")
        if cart["eta_minutes"] is not None:
            lines.append(f"Estimated delivery: {cart['eta_minutes']} min.")
        pending = self.state.get("pending")
        if pending and pending.get("revision") == cart["revision"] and pending.get("expires_at"):
            if datetime.fromisoformat(pending["expires_at"]).timestamp() > self.commerce.clock():
                question = "Confirm this total above ₹2,000?" if pending.get("asked_again") else "Place this order?"
                return self.reply("\n".join(lines + [question]), ("Yes", "Not now"))
        self.state.pop("pending", None)
        return self.reply("\n".join(lines), ("Review my cart",))

    @staticmethod
    def option_for(options, text):
        match = re.fullmatch(r"(?:(?:add|take|i'll (?:take|have))\s+)?(?:the\s+)?(first|second|third)(?:\s+(?:one|option|dish))?(?:\s+please)?[.!?]*", text)
        if match:
            position = ORDINAL[match[1]]
            return options[position] if position < len(options) else None
        selected = re.sub(r"(?:[, ]+please)?[.!?]+$", "", text)
        exact = [option for option in options if selected in (
            norm(option["name"]),
            norm("add " + option["name"] + " from " + option["restaurant_name"]),
        )]
        return exact[0] if len(exact) == 1 else None

    def check_allergens(self, text, protection):
        allergy = re.search(r"\b(?:allergic\s+to|allerg(?:y|ies)\s*(?::|to))\s+([^\n.!?]+)", text)
        if allergy:
            declaration = re.split(r"[,;]\s*(?:(?:i\b|i'm\b|please\b|can\b|order\b)|but\b)|\s+but\s+", allergy[1], maxsplit=1)[0]
            for item in re.split(r"\s*(?:,|\band\b|\bor\b)\s*", declaration):
                item = re.sub(r"\s+(?:please|too|also)\s*$", "", item.strip())
                if item and not allergen_requests("without " + item, self.commerce.catalog.allergens):
                    return self.reply("I can’t verify " + item + " from this catalogue. Which listed allergen should I check?")
        excluded = self.user["profile"]["allergens"] + self.state.get("constraints", {}).get("exclude_allergens", []) + protection.get("exclude_allergens", [])
        unknown = self.commerce.catalog.untracked_allergens(list(dict.fromkeys(excluded)))
        if unknown:
            return self.reply("The catalogue doesn’t track " + ", ".join(unknown) + ". I can’t verify a matching dish.")
        return None

    def batch_candidates(self, text, limits, search, cart):
        if re.search(r"\s(?:and|plus)\s|,", search.get("dish_query", "")):
            return None
        segments = re.split(r"\s+(?:and(?:\s+also)?|plus)\s+|,\s*", text)
        requested, unclear = [], []
        for index, segment in enumerate(segments):
            if re.match(r"(?:no|not|without|exclude|avoid|bina|i am|i'm|allergic|under|within|with no|"
                        r"(?:my )?budget|less than|by|please|that|can you|(?:pure )?veg|vegetarian|jain|eggetarian|nonveg)\b", segment):
                continue
            named = references(segment, self.commerce.catalog, self.user["profile"]["city"])
            if "dish_query" in named:
                requested.append((named["dish_query"], portions(segment) or 1, named.get("restaurant_name")))
            elif index and re.search(r"\band(?: also)?\s+" + re.escape(segment), text):
                unclear.append(segment)
        if requested and unclear:
            return self.reply("I found " + requested[0][0] + ". What other dish would you like to add?")
        if len({dish for dish, _, _ in requested}) < 2:
            return None
        if len(requested) > 8 or any(not 1 <= quantity <= 50 for _, quantity, _ in requested):
            return self.reply("Please choose up to eight dishes and 1 to 50 portions of each.")
        budget = paise(limits["max_total"]) - paise(cart["total"]) if "max_total" in limits else None
        if budget is not None and budget <= 0:
            return self.reply("Your cart already uses this order’s budget. Which item should I change?")
        shared = {key: value for key, value in search.items() if key not in ("cuisine", "dish_query")}
        candidates = []
        for dish, quantity, restaurant_name in requested:
            query = limits | shared | {"dish_query": dish, "limit": 20}
            if budget is not None:
                query["max_price"] = min(query.get("max_price", 100000), budget / (100 * quantity))
                if query["max_price"] < 0.01:
                    return self.reply("The requested portions can’t fit in the remaining budget. How many would you like?")
                query["sort"] = "price"
            if restaurant_name:
                query["restaurant_name"] = restaurant_name
            choices = self.tool("search_restaurants", query)["dishes"]
            if not choices:
                return self.reply("I couldn’t find " + dish + " that meets your requirements. Which dish should I try instead?")
            candidates.append((quantity, choices))
        cheapest_options = [min(options, key=lambda item: paise(item["price"])) for _, options in candidates]
        cheapest = sum(paise(item["price"]) * count for item, (count, _) in zip(cheapest_options, candidates))
        preferred = budget if budget is not None else paise(self.user["profile"]["budget"]) - paise(cart["total"])
        if budget is not None and cheapest > budget:
            return self.reply("These dishes cannot fit together within your remaining budget. Which dish should I change?")
        if cheapest > preferred:
            selections = [options[0] for _, options in candidates]
        else:
            selections = cheapest_options
            spare = preferred - cheapest
            for index, (count, options) in enumerate(candidates):
                base = paise(selections[index]["price"])
                item = next(candidate for candidate in options if (paise(candidate["price"]) - base) * count <= spare)
                spare -= (paise(item["price"]) - base) * count
                selections[index] = item
        items = [{"dish_id": item["dish_id"], "quantity": count} for item, (count, _) in zip(selections, candidates)]
        self.tool("add_to_cart", limits | {"action": "add_many", "items": items, "expected_revision": cart["revision"]})
        return self.review()

    def browse(self, text, message, quantity, protection, filters, read_only):
        limits = self.state["constraints"]
        location = self.user["profile"]["city"]
        named = references(text, self.commerce.catalog, location)
        wants_order = bool(ORDER_REQUEST.search(text) or ("dish_query" in named and (
            quantity or re.search(r"\bplease\b", text) and not re.match(r"(?:find|show|recommend|suggest)\b", text))))
        if not (named or protection or filters) and text not in ("hi", "hey", "hello", "namaste", "help"):
            interpreted, self.cost = interpret_with_model(message, self.state.get("last_message"))
            if interpreted.get("dish"):
                named["dish_query"] = interpreted["dish"]
            if interpreted.get("cuisine"):
                filters["cuisine"] = interpreted["cuisine"]
            wants_order = wants_order or interpreted.get("action") == "order"
        self.state["last_message"] = message
        awaiting = self.state.pop("awaiting", False)
        previous = self.state.get("search", {}) if awaiting else {}
        if "dish_query" in named or "restaurant_name" in named or "cuisine" in filters:
            previous = {key: value for key, value in previous.items() if key not in ("dish_query", "cuisine", "restaurant_name")}
        search = previous | filters | named
        wants_order = not read_only and bool(wants_order or (awaiting and self.state.get("wants_order")))
        if not (search or protection or (awaiting and limits)):
            self.state.update(awaiting=True, wants_order=wants_order, search={})
            return self.reply("What dish or cuisine are you craving?", ("Spicy vegetarian under ₹300", "Jain meals", "Fastest biryani"))
        cart = self.tool("view_cart") if wants_order else None
        if wants_order and (multi := self.batch_candidates(text, limits, search, cart)) is not None:
            return multi
        units = quantity or 1
        maximum = limits.get("max_total")
        if maximum is not None and cart:
            maximum = (paise(maximum) - paise(cart["total"])) / 100
        if maximum is None and not (wants_order and (search.get("dish_query") or quantity)):
            maximum = self.user["profile"]["budget"]
            if cart:
                maximum = (paise(maximum) - paise(cart["total"])) / 100
        if maximum is not None and maximum <= 0:
            return self.reply("Your cart already uses this order’s budget. Which item should I change?")
        guard = {"max_price": min(search.get("max_price", 100000), maximum / units)} if maximum is not None else {}
        if guard.get("max_price", 1) < 0.01:
            return self.reply("The requested portions can’t fit in the remaining budget. How many would you like?")
        query = limits | search | guard | {"limit": 18}
        if wants_order and maximum is None:
            preferred = (paise(self.user["profile"]["budget"]) - paise(cart["total"])) / (100 * units)
            if preferred >= 0.01:
                results = self.tool("search_restaurants", query | {"max_price": min(query.get("max_price", 100000), preferred)})
            else:
                results = {"dishes": []}
            if not results["dishes"]:
                results = self.tool("search_restaurants", query)
        else:
            results = self.tool("search_restaurants", query)
        choices, used = [], set()
        for dish in results["dishes"]:
            key = norm(dish["name"]), dish["restaurant_id"]
            if key not in used:
                choices.append(dish)
                used.add(key)
                if len(choices) == 3:
                    break
        self.state["options"] = choices
        if not choices:
            self.state.update(awaiting=True, wants_order=wants_order, search={})
            if search.get("restaurant_name"):
                return self.reply("I couldn’t find an open match for " + search["restaurant_name"] + " in " + location +
                                  ". Which restaurant should I try instead?")
            label = search.get("dish_query") or search.get("cuisine") or "a matching dish"
            budget = " within " + price(maximum) if maximum is not None else ""
            return self.reply("I couldn’t find " + label + budget +
                              " that meets your requirements. Which other dish or cuisine should I try?")
        if wants_order:
            self.tool("add_to_cart", limits | {"dish_id": choices[0]["dish_id"], "quantity": units,
                                             "expected_revision": cart["revision"]})
            return self.review()
        self.emit("recommendations", {"items": choices})
        summary = [f"{item['name']} from {item['restaurant_name']} · {price(item['price'])}" +
                   (f" · {item['eta_minutes']} min" if item["eta_minutes"] is not None else "") for item in choices]
        return self.reply("\n".join(summary + ["Which one would you like?"]),
                          (f"Add {item['name']} from {item['restaurant_name']}" for item in choices))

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
            self.state.pop("edit_question", None)
            return self.reply("Your items are still in your cart.")
        if (re.search(r"\b(?:view|show|what.s in|open)\b.*\bcart\b", text)
                or re.fullmatch(r"(?:what(?:'s| is) (?:the |my )?(?:total|eta|delivery (?:time|estimate))|"
                                r"how much (?:will|does) (?:that|it|this) cost|how long (?:will|does) (?:that|it|delivery) take)[?. ]*", text)):
            return self.cart_details()
        self.state.pop("pending", None)
        read_only = bool(NO_MUTATION.search(text))
        order_id = re.search(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", text)
        order_arg = {"order_id": order_id[0]} if order_id else {}
        command_start = r"^(?:please\s+|(?:can|could|would) you\s+)?"
        if not read_only and re.search(command_start + r"cancel\b.*\border\b", text):
            order = self.tool("cancel_order", order_arg)
            self.emit("order", order)
            return self.reply("Your order is cancelled.")
        if re.search(r"\btrack\b|\b(?:status|where.+)\b.*\border\b|\border status\b", text):
            order = self.tool("track_order", order_arg)
            self.emit("order", order)
            return self.reply("Your order is " + order["status"].lower().replace("_", " ") + ".")
        if not read_only and re.search(command_start + r"(?:empty|clear)\b.*\bcart\b", text):
            self.tool("add_to_cart", {"action": "clear"})
            self.state.clear()
            return self.reply("I emptied your cart.")
        if re.fullmatch(r"(?:checkout|check out|review(?: my| the)? (?:cart|order)|preview(?: my| the)? order|place (?:my|the) order)[.!?]?", text):
            return self.review()

        quantity = portions(text)
        if quantity is not None and not 1 <= quantity <= 50:
            return self.reply("How many portions from 1 to 50 would you like?")
        protection, filters = extract(text, self.commerce.catalog)
        if blocked := self.check_allergens(text, protection):
            return blocked
        limits = merge_constraints(self.state.get("constraints", {}), protection)
        self.state["constraints"] = limits
        question = self.state.pop("edit_question", None)
        if not read_only and EDIT_ACTION.search(text):
            return self.edit(text, quantity, filters)
        if not read_only and question and not ORDER_REQUEST.search(text):
            amount = question.get("quantity") if "selection" not in question else portions(text, bare=True)
            if amount is not None and not 1 <= amount <= 50:
                self.state["edit_question"] = question
                return self.reply("How many portions from 1 to 50 would you like?")
            selection = question.get("selection", text)
            return self.edit(question["text"], amount, question["filters"] | filters, selection, question["revision"])
        if not read_only and re.search(r"\b(?:usual|reorder|same as last time)\b", text):
            prior = self.tool("track_order")
            if len(prior["items"]) != 1:
                return self.reply("Which dish from your last order would you like?")
            item = prior["items"][0]
            self.tool("add_to_cart", limits | {"dish_id": item["dish_id"], "quantity": quantity or item["quantity"]})
            return self.review()
        if not read_only and (option := self.option_for(self.state.get("options", []), text)):
            self.tool("add_to_cart", limits | {"dish_id": option["dish_id"], "quantity": quantity or 1})
            return self.review()
        return self.browse(text, message, quantity, protection, filters, read_only)
