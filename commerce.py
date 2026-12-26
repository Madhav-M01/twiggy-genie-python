"""User-scoped commerce and transactional checkout."""
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import scrypt, sha256
from hmac import compare_digest
from math import isfinite
from pathlib import Path
from secrets import token_bytes, token_urlsafe
from threading import RLock
from time import time
from uuid import uuid4
import json
import re
import sqlite3

from catalog import DIETS, allergen_match, city_key, is_open, norm, paise, permits, travel_minutes

STAGES = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")

class Problem(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.status = code, status

def require(condition, code, message, status=400):
    if not condition:
        raise Problem(code, message, status)

def digest(secret):
    return sha256(secret.encode()).hexdigest()

def iso(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat().replace("+00:00", "Z")

def is_number(value):
    return type(value) is int or (type(value) is float and isfinite(value))

def merge_constraints(old, new):
    result = old | {key: new[key] for key in ("diet", "max_total", "max_eta_minutes") if key in new}
    if "exclude_allergens" in new:
        result["exclude_allergens"] = list(dict.fromkeys(old.get("exclude_allergens", []) + new["exclude_allergens"]))
    return result

class Commerce:
    def __init__(self, catalog, database, clock=time, stage_seconds=15, confirmation_seconds=300):
        self.catalog, self.clock = catalog, clock
        self.stage_seconds, self.confirmation_seconds = stage_seconds, confirmation_seconds
        self.lock = RLock()
        if database != ":memory:":
            Path(database).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(database, check_same_thread=False, isolation_level=None, timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, email TEXT UNIQUE, salt BLOB, password BLOB,
                profile TEXT NOT NULL, eval INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS carts (user_id TEXT PRIMARY KEY REFERENCES users(id), revision INTEGER NOT NULL DEFAULT 0,
                lines TEXT NOT NULL DEFAULT '{}', constraints TEXT NOT NULL DEFAULT '{}');
            CREATE TABLE IF NOT EXISTS confirmations (id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                revision INTEGER NOT NULL, expires REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0);
            CREATE INDEX IF NOT EXISTS confirmations_by_user ON confirmations(user_id, expires);
            CREATE TABLE IF NOT EXISTS orders (id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                placed REAL NOT NULL, cancelled REAL, snapshot TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS orders_by_user ON orders(user_id, placed DESC);
            CREATE TABLE IF NOT EXISTS chats (user_id TEXT NOT NULL REFERENCES users(id), id TEXT NOT NULL,
                state TEXT NOT NULL, PRIMARY KEY(user_id,id));
        """)

    @contextmanager
    def transaction(self):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self.db.rollback()
                raise
            else:
                self.db.commit()

    def profile(self, raw, evaluation=False):
        require(isinstance(raw, dict), "INVALID_PROFILE", "Provide a delivery profile.")
        diet = norm(raw.get("diet", "nonveg")).replace("-", "").replace(" ", "")
        diet = {"vegetarian": "veg", "nonvegetarian": "nonveg"}.get(diet, diet)
        city = next((name for name in self.catalog.cities if city_key(name) == city_key(raw.get("city"))), None)
        allergens, budget, address = raw.get("allergens", []), raw.get("budget", 500), raw.get("address", "")
        require(diet in DIETS, "INVALID_DIET", "Choose veg, Jain, eggetarian, or nonveg.")
        require(city, "INVALID_CITY", "Choose a supported city: " + ", ".join(self.catalog.cities) + ".")
        require(isinstance(allergens, list) and len(allergens) <= 40
                and all(isinstance(item, str) and 0 < len(item.strip()) <= 80 for item in allergens),
                "INVALID_ALLERGENS", "Enter allergens as a list of ingredient names.")
        require(is_number(budget) and 0 < budget <= 100_000, "INVALID_BUDGET", "Enter a budget between ₹0 and ₹100,000.")
        require(isinstance(address, str) and len(address) <= 350 and (evaluation or len(address.strip()) >= 4),
                "INVALID_ADDRESS", "Enter a delivery address.")
        profile = {"diet": diet, "city": city, "address": address.strip() or city,
                   "allergens": list(dict.fromkeys(map(norm, allergens))), "budget": budget}
        if "lat" in raw or "lng" in raw:
            lat, lng = raw.get("lat"), raw.get("lng")
            require(is_number(lat) and abs(lat) <= 90 and is_number(lng) and abs(lng) <= 180,
                    "INVALID_COORDINATES", "Provide valid delivery coordinates.")
            profile.update(lat=lat, lng=lng)
        return profile

    @staticmethod
    def password_hash(password, salt):
        return scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=64)

    def new_session(self, user_id, days=7):
        token = token_urlsafe(32)
        self.db.execute("INSERT INTO sessions VALUES (?,?,?)", (digest(token), user_id, self.clock() + days * 86400))
        return token

    def create_user(self, profile, email=None, salt=None, password=None, evaluation=False):
        user_id = str(uuid4())
        with self.transaction():
            self.db.execute("INSERT INTO users VALUES (?,?,?,?,?,?)", (user_id, email, salt, password, json.dumps(profile), evaluation))
            self.db.execute("INSERT INTO carts(user_id) VALUES (?)", (user_id,))
            return self.new_session(user_id, 1 if evaluation else 7)

    def signup(self, data):
        email = norm(data.get("email"))
        password = data.get("password")
        require(len(email) <= 254 and re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email), "INVALID_EMAIL", "Enter a valid email.")
        require(isinstance(password, str) and 10 <= len(password) <= 128, "INVALID_PASSWORD", "Use a password of 10 to 128 characters.")
        profile = self.profile(data.get("profile", data))
        salt = token_bytes(16)
        try:
            token = self.create_user(profile, email, salt, self.password_hash(password, salt))
        except sqlite3.IntegrityError as error:
            if "users.email" not in str(error):
                raise
            raise Problem("EMAIL_EXISTS", "This email already has an account.", 409) from error
        return {"token": token, "profile": profile}

    def login(self, data):
        password = data.get("password")
        supplied = password if isinstance(password, str) and len(password) <= 128 else ""
        with self.lock:
            user = self.db.execute("SELECT * FROM users WHERE email=?", (norm(data.get("email")),)).fetchone()
        entered = self.password_hash(supplied, user["salt"] if user else bytes(16))
        valid = compare_digest(entered, user["password"] if user else bytes(64))
        require(user and valid, "UNAUTHORIZED", "Email or password is incorrect.", 401)
        with self.transaction():
            return {"token": self.new_session(user["id"]), "profile": json.loads(user["profile"])}

    def eval_token(self, data):
        return {"token": self.create_user(self.profile(data, evaluation=True), evaluation=True)}

    def authenticate(self, token):
        with self.lock:
            row = self.db.execute("""
                SELECT u.id,u.email,u.profile,u.eval FROM sessions s JOIN users u ON s.user_id=u.id
                WHERE s.token=? AND s.expires>?
            """, (digest(token), self.clock())).fetchone() if 0 < len(token) <= 128 else None
        require(row, "UNAUTHORIZED", "A valid account token is required.", 401)
        return dict(row) | {"profile": json.loads(row["profile"])}

    def update_profile(self, user, data):
        with self.transaction():
            current = self.current_user(user)
            profile = self.profile(current["profile"] | data, evaluation=bool(user["eval"]))
            self.db.execute("UPDATE users SET profile=? WHERE id=?", (json.dumps(profile), user["id"]))
            self.db.execute("UPDATE carts SET revision=revision+1 WHERE user_id=?", (user["id"],))
        return profile

    def logout(self, token):
        with self.lock:
            self.db.execute("DELETE FROM sessions WHERE token=?", (digest(token),))

    def current_user(self, user):
        row = self.db.execute("SELECT profile FROM users WHERE id=?", (user["id"],)).fetchone()
        return user | {"profile": json.loads(row["profile"])}

    def load_chat(self, user, chat_id):
        with self.lock:
            row = self.db.execute("SELECT state FROM chats WHERE user_id=? AND id=?", (user["id"], chat_id)).fetchone()
        return json.loads(row["state"]) if row else {}

    def save_chat(self, user, chat_id, state):
        with self.lock:
            self.db.execute("INSERT INTO chats VALUES (?,?,?) ON CONFLICT(user_id,id) DO UPDATE SET state=excluded.state",
                            (user["id"], chat_id, json.dumps(state)))

    def restaurant_for(self, user, restaurant_id):
        row = self.catalog.restaurants.get(restaurant_id)
        require(row and city_key(row["city"]) == city_key(user["profile"]["city"]), "RESTAURANT_NOT_FOUND",
                "That restaurant is unavailable in your delivery city.", 404)
        return row

    def conflict(self, profile, dish, constraints):
        if not permits(profile["diet"], dish) or ("diet" in constraints and not permits(constraints["diet"], dish)):
            return "DIET_CONFLICT"
        excluded = profile["allergens"] + constraints.get("exclude_allergens", [])
        if self.catalog.untracked_allergens(excluded):
            return "ALLERGEN_UNVERIFIED"
        ingredients = dish["allergens"]
        if excluded and (not isinstance(ingredients, list)
                         or any(allergen_match(avoid, ingredient) for avoid in excluded for ingredient in ingredients)):
            return "ALLERGEN_CONFLICT"
        return None

    def dish_view(self, user, dish, restaurant):
        travel = travel_minutes(user["profile"], restaurant)
        return {
            "dish_id": dish["id"], "restaurant_id": restaurant["id"], "name": dish["name"],
            "restaurant_name": restaurant["name"], "cuisines": [restaurant["cuisine"]], "price": dish["price_paise"] / 100,
            "vegetarian": dish["veg_type"] == "veg", "jain_friendly": dish["jain_friendly"], "egg_only": dish["veg_type"] == "egg",
            "allergens": dish["allergens"] or [], "allergen_data_known": isinstance(dish["allergens"], list),
            "spice_level": dish["spice_level"], "rating": dish["rating"], "prep_minutes": dish["prep_minutes"],
            "eta_minutes": dish["prep_minutes"] + travel if travel is not None else None,
        }

    def dish_matches(self, user, restaurant, query):
        result = []
        for dish in self.catalog.menus[restaurant["id"]]:
            if self.conflict(user["profile"], dish, query):
                continue
            name = norm(dish["name"])
            scope = name + " " + norm(restaurant["name"])
            if (not all(word in scope for word in norm(query.get("query")).split())
                    or norm(query.get("dish_query")) not in name
                    or norm(query.get("cuisine")) not in norm(restaurant["cuisine"])):
                continue
            view = self.dish_view(user, dish, restaurant)
            if any(view[flag] != query[key] for key, flag in (("veg", "vegetarian"), ("jain_friendly", "jain_friendly")) if key in query):
                continue
            upper = (("max_price", "price"), ("max_total", "price"), ("max_eta_minutes", "eta_minutes"), ("max_spice_level", "spice_level"))
            lower = (("min_rating", "rating"), ("min_spice_level", "spice_level"))
            if any(view[field] is None or view[field] > query[key] for key, field in upper if key in query):
                continue
            if any(view[field] is None or view[field] < query[key] for key, field in lower if key in query):
                continue
            result.append(view)
        return sorted(result, key=lambda row: self.ranking(row, query.get("sort")))

    @staticmethod
    def ranking(dish, sort):
        eta = dish["eta_minutes"] if dish["eta_minutes"] is not None else float("inf")
        price, rating = dish["price"], -dish["rating"]
        return {"price": (price, rating, eta), "eta": (eta, price, rating)}.get(sort, (rating, eta, price))

    def search(self, user, query):
        city = city_key(user["profile"]["city"])
        if query.get("city") and city_key(query["city"]) != city:
            return {"restaurants": [], "dishes": []}
        groups, matches = [], []
        for restaurant in self.catalog.restaurants.values():
            if city_key(restaurant["city"]) != city or norm(query.get("restaurant_name")) not in norm(restaurant["name"]):
                continue
            open_now = is_open(restaurant, self.clock())
            if not open_now and query.get("open_only", True):
                continue
            menu = self.dish_matches(user, restaurant, query)
            if menu:
                groups.append({"id": restaurant["id"], "restaurant_id": restaurant["id"], "name": restaurant["name"],
                               "city": restaurant["city"], "cuisines": [restaurant["cuisine"]],
                               "is_open": open_now, "rating": restaurant["rating"], "matching_dishes": menu[:4]})
                matches.extend(menu)
        sort = query.get("sort")
        return {"restaurants": sorted(groups, key=lambda row: self.ranking(row["matching_dishes"][0], sort))[:query.get("limit", 12)],
                "dishes": sorted(matches, key=lambda row: self.ranking(row, sort))[:query.get("limit", 12)]}

    def menu(self, user, query):
        restaurant = self.restaurant_for(user, query["restaurant_id"])
        return {"restaurant_id": restaurant["id"], "name": restaurant["name"], "is_open": is_open(restaurant, self.clock()),
                "dishes": self.dish_matches(user, restaurant, query)[:query.get("limit", 40)]}

    def cart_row(self, user):
        row = self.db.execute("SELECT revision,lines,constraints FROM carts WHERE user_id=?", (user["id"],)).fetchone()
        return row["revision"], json.loads(row["lines"]), json.loads(row["constraints"])

    def save_cart(self, user, revision, lines, constraints):
        self.db.execute("UPDATE carts SET revision=?,lines=?,constraints=? WHERE user_id=?",
                        (revision, json.dumps(lines), json.dumps(constraints), user["id"]))

    def snapshot(self, user, revision, lines, constraints, validate=False):
        items, total, eta = [], 0, 0
        for dish_id, quantity in lines.items():
            dish = self.catalog.dishes.get(dish_id)
            require(dish, "DISH_NOT_FOUND", "This dish is no longer available.", 404)
            restaurant = self.restaurant_for(user, dish["restaurant_id"]) if validate else self.catalog.restaurants[dish["restaurant_id"]]
            if validate:
                require(is_open(restaurant, self.clock()), "RESTAURANT_CLOSED", restaurant["name"] + " is closed.", 409)
                conflict = self.conflict(user["profile"], dish, constraints)
                if conflict:
                    if conflict == "ALLERGEN_UNVERIFIED":
                        raise Problem(conflict, "The catalogue cannot verify an allergen you asked to avoid.", 409)
                    reason = " conflicts with your diet." if conflict == "DIET_CONFLICT" else " cannot be cleared against your allergens."
                    raise Problem(conflict, dish["name"] + reason, 409)
            view = self.dish_view(user, dish, restaurant)
            amount = dish["price_paise"] * quantity
            total += amount
            eta = None if eta is None or view["eta_minutes"] is None else max(eta, view["eta_minutes"])
            items.append(view | {"quantity": quantity, "line_total": amount / 100})
        if validate and "max_total" in constraints:
            require(total <= paise(constraints["max_total"]), "OVER_BUDGET", "The total exceeds your requested budget.", 409)
        if validate and "max_eta_minutes" in constraints:
            require(eta is not None and eta <= constraints["max_eta_minutes"], "ETA_LIMIT", "The cart cannot meet your delivery deadline.", 409)
        budget = user["profile"]["budget"]
        return {"items": items, "total": total / 100, "revision": revision, "currency": "INR",
                "eta_minutes": eta if items else None, "default_budget": budget,
                "exceeds_default_budget": total > paise(budget), "requires_extra_confirmation": total > 200000}

    def cart(self, user, _=None):
        with self.lock:
            return self.snapshot(self.current_user(user), *self.cart_row(user))

    def edit(self, user, args):
        with self.transaction():
            user = self.current_user(user)
            revision, lines, constraints = self.cart_row(user)
            require(args.get("expected_revision", revision) == revision, "CART_CHANGED", "Your cart changed. Review and try again.", 409)
            action, dish_id = args.get("action", "add"), args.get("dish_id")
            if action == "clear":
                lines.clear()
            elif action == "add_many":
                require(args.get("items"), "MISSING_ARGUMENT", "Provide at least one dish to add.")
                for item in args["items"]:
                    self.add_portions(lines, item["dish_id"], item.get("quantity", 1))
            elif action == "remove":
                require(dish_id in lines, "NOT_IN_CART", "That dish is not in your cart.", 404)
                del lines[dish_id]
            else:
                require(dish_id in self.catalog.dishes, "DISH_NOT_FOUND", "That dish could not be found.", 404)
                if action == "set":
                    require(dish_id in lines, "NOT_IN_CART", "That dish is not in your cart.", 404)
                if action == "replace":
                    old = args.get("replace_dish_id")
                    require(old in lines, "NOT_IN_CART", "The dish to replace is not in your cart.", 404)
                    del lines[old]
                quantity = args.get("quantity", 1) + (lines.get(dish_id, 0) if action == "add" else 0)
                require(1 <= quantity <= 50, "QUANTITY_LIMIT", "Choose up to 50 portions of one dish.")
                lines[dish_id] = quantity
            require(len(lines) <= 30, "CART_LIMIT", "Choose up to 30 different dishes.")
            revision += 1
            constraints = merge_constraints(constraints, args) if lines else {}
            result = self.snapshot(user, revision, lines, constraints, action not in ("remove", "clear"))
            self.save_cart(user, revision, lines, constraints)
            return result

    def add_portions(self, lines, dish_id, quantity):
        require(dish_id in self.catalog.dishes, "DISH_NOT_FOUND", "That dish could not be found.", 404)
        combined = lines.get(dish_id, 0) + quantity
        require(1 <= combined <= 50, "QUANTITY_LIMIT", "Choose up to 50 portions of one dish.")
        lines[dish_id] = combined

    def preview(self, user, args):
        with self.transaction():
            user = self.current_user(user)
            revision, lines, constraints = self.cart_row(user)
            require(lines, "EMPTY_CART", "Add a dish before reviewing your order.", 409)
            updated = merge_constraints(constraints, args)
            if updated != constraints:
                revision += 1
                self.save_cart(user, revision, lines, updated)
            result = self.snapshot(user, revision, lines, updated, True)
            token, expiry = token_urlsafe(32), self.clock() + self.confirmation_seconds
            self.db.execute("DELETE FROM confirmations WHERE user_id=? AND (expires<=? OR revision<>?)",
                            (user["id"], self.clock(), revision))
            self.db.execute("INSERT INTO confirmations(id,user_id,revision,expires) VALUES (?,?,?,?)",
                            (digest(token), user["id"], revision, expiry))
            extra = result["requires_extra_confirmation"]
            message = "Ask again for approval of the total above ₹2,000." if extra else "Show the total and ask for approval."
            return result | {"confirmation_id": token, "expires_at": iso(expiry), "message": message}

    def place(self, user, args):
        with self.transaction():
            user = self.current_user(user)
            revision, lines, constraints = self.cart_row(user)
            token = digest(args["confirmation_id"])
            confirmation = self.db.execute("SELECT * FROM confirmations WHERE id=? AND user_id=?", (token, user["id"])).fetchone()
            require(confirmation and not confirmation["used"] and confirmation["revision"] == revision
                    and confirmation["expires"] > self.clock(), "INVALID_CONFIRMATION", "Review the current cart for a new confirmation.", 409)
            result = self.snapshot(user, revision, lines, constraints, True)
            require(not result["requires_extra_confirmation"] or args.get("confirm_high_value") is True,
                    "HIGH_VALUE_CONFIRM_REQUIRED", "Ask again for approval of the total above ₹2,000.", 409)
            confirmed_high_value = result["requires_extra_confirmation"] and args.get("confirm_high_value") is True
            require(not result["exceeds_default_budget"] or args.get("confirm_over_budget") is True or confirmed_high_value,
                    "OVER_DEFAULT_BUDGET_CONFIRM_REQUIRED", "Get approval for the total above the default budget.", 409)
            order_id, placed = str(uuid4()), self.clock()
            order = result | {"delivery_address": user["profile"]["address"], "city": user["profile"]["city"]}
            self.db.execute("INSERT INTO orders(id,user_id,placed,snapshot) VALUES (?,?,?,?)", (order_id, user["id"], placed, json.dumps(order)))
            self.db.execute("UPDATE confirmations SET used=1 WHERE id=?", (token,))
            self.save_cart(user, revision + 1, {}, {})
            return self.order_view({"id": order_id, "placed": placed, "cancelled": None, "snapshot": json.dumps(order)})

    def select_order(self, user, order_id):
        if order_id:
            return self.db.execute("SELECT * FROM orders WHERE user_id=? AND id=?", (user["id"], order_id)).fetchone()
        return self.db.execute("SELECT * FROM orders WHERE user_id=? ORDER BY placed DESC,rowid DESC LIMIT 1", (user["id"],)).fetchone()

    def order_view(self, row):
        require(row, "ORDER_NOT_FOUND", "That order could not be found.", 404)
        end = self.clock() if row["cancelled"] is None else row["cancelled"]
        count = min(len(STAGES), max(1, int((end - row["placed"]) / self.stage_seconds) + 1))
        history = [{"status": status, "at": iso(row["placed"] + offset * self.stage_seconds)} for offset, status in enumerate(STAGES[:count])]
        if row["cancelled"] is not None:
            history.append({"status": "CANCELLED", "at": iso(row["cancelled"])})
        return json.loads(row["snapshot"]) | {"order_id": row["id"], "status": history[-1]["status"], "history": history,
                                              "placed_at": history[0]["at"]}

    def track(self, user, query):
        with self.lock:
            return self.order_view(self.select_order(user, query.get("order_id")))

    def orders(self, user):
        with self.lock:
            return [self.order_view(row) for row in self.db.execute(
                "SELECT * FROM orders WHERE user_id=? ORDER BY placed DESC,rowid DESC LIMIT 30", (user["id"],))]

    def cancel(self, user, query):
        with self.transaction():
            row = self.select_order(user, query.get("order_id"))
            status = self.order_view(row)
            if status["status"] == "CANCELLED":
                return status
            require(status["status"] in ("PLACED", "ACCEPTED"), "CANCELLATION_WINDOW_CLOSED", "This order has entered preparation.", 409)
            cancelled = self.clock()
            self.db.execute("UPDATE orders SET cancelled=? WHERE id=? AND user_id=?", (cancelled, row["id"], user["id"]))
            return self.order_view(dict(row) | {"cancelled": cancelled})
