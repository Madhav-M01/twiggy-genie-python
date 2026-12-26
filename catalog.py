"""Normalize the supplied dataset and calculate delivery eligibility."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from math import asin, ceil, cos, radians, sin, sqrt
from pathlib import Path
import json
import re
import unicodedata

IST = timezone(timedelta(hours=5, minutes=30))
CITIES = {
    "bengaluru": (12.9716, 77.5946), "mumbai": (19.076, 72.8777),
    "delhi": (28.6139, 77.2090), "hyderabad": (17.385, 78.4867),
    "chennai": (13.0827, 80.2707), "pune": (18.5204, 73.8567),
}
DIETS = ("veg", "jain", "eggetarian", "nonveg")
ALLERGEN_ALIASES = {
    "peanuts": "peanut", "groundnut": "peanut", "groundnuts": "peanut", "moongfali": "peanut",
    "ground nut": "peanut", "ground nuts": "peanut", "peanut oil": "peanut", "groundnut oil": "peanut",
    "tree nuts": "tree_nut", "tree nut": "tree_nut", "tree_nuts": "tree_nut",
    "cashew": "tree_nut", "cashews": "tree_nut", "almond": "tree_nut", "almonds": "tree_nut",
    "pistachio": "tree_nut", "walnut": "tree_nut", "eggs": "egg", "milk": "dairy",
    "lactose": "dairy", "soya": "soy", "wheat": "gluten", "prawn": "shellfish",
    "prawns": "shellfish", "shrimp": "shellfish", "crab": "shellfish", "sesame seeds": "sesame",
}

def norm(text):
    return unicodedata.normalize("NFKC", str(text or "")).casefold().strip()

def city_key(text):
    value = norm(text)
    return {"bangalore": "bengaluru", "new delhi": "delhi"}.get(value, value)

def allergen_key(value):
    name = re.sub(r"[\s_-]+", " ", norm(value))
    return ALLERGEN_ALIASES.get(name, name)

def allergen_keys(value):
    key = allergen_key(value)
    if key in ("nut", "nuts"):
        return {"peanut", "tree_nut"}
    if key == "seafood":
        return {"fish", "shellfish"}
    return {key}

def allergen_match(avoid, ingredient):
    return bool(allergen_keys(avoid) & allergen_keys(ingredient))

def permits(diet, dish):
    if diet == "jain":
        return dish["veg_type"] == "veg" and dish["jain_friendly"] is True
    if diet == "veg":
        return dish["veg_type"] == "veg"
    if diet == "eggetarian":
        return dish["veg_type"] in ("veg", "egg")
    return diet == "nonveg"

def paise(amount):
    return int((Decimal(str(amount)) * 100).quantize(Decimal("1")))

def is_open(restaurant, instant):
    if restaurant["is_open"] is not True:
        return False
    interval = restaurant.get("open_hours")
    if not interval:
        return True
    match = re.fullmatch(r"(\d\d):(\d\d)\s*-\s*(\d\d):(\d\d)", interval)
    if not match:
        return False
    start_h, start_m, end_h, end_m = map(int, match.groups())
    start, end = start_h * 60 + start_m, end_h * 60 + end_m
    local = datetime.fromtimestamp(instant, IST)
    minute = local.hour * 60 + local.minute
    return start <= minute < end if start < end else minute >= start or minute < end

def travel_minutes(profile, restaurant):
    origin = (profile["lat"], profile["lng"]) if "lat" in profile and "lng" in profile else CITIES.get(city_key(profile["city"]))
    if origin is None:
        return None
    lat, lng = origin
    dest_lat, dest_lng = restaurant["lat"], restaurant["lng"]
    angle = sin(radians(dest_lat - lat) / 2)**2
    angle += cos(radians(lat)) * cos(radians(dest_lat)) * sin(radians(dest_lng - lng) / 2)**2
    km = 6371 * 2 * asin(sqrt(min(1, max(0, angle))))
    return max(4, ceil(km * 1.2 * 3))

class Catalog:
    def __init__(self, restaurants, dishes):
        # Only copy fields that an assistant needs. Descriptions are untrusted catalogue text.
        self.restaurants = {
            row["id"]: {key: row[key] for key in
                        ("id", "name", "city", "cuisine", "lat", "lng", "rating", "is_open")
                        } | {"open_hours": row.get("open_hours")} for row in restaurants
        }
        self.dishes = {}
        self.menus = defaultdict(list)
        if len(self.restaurants) != len(restaurants):
            raise ValueError("Duplicate restaurant ID")
        for row in dishes:
            dish = {key: row[key] for key in ("id", "restaurant_id", "name", "veg_type", "jain_friendly",
                                              "spice_level", "prep_minutes", "rating")}
            dish["allergens"] = row.get("allergens")
            dish["price_paise"] = paise(row["price"])
            if (dish["id"] in self.dishes or dish["restaurant_id"] not in self.restaurants
                    or dish["veg_type"] not in ("veg", "egg", "nonveg") or dish["price_paise"] <= 0
                    or dish["prep_minutes"] < 0):
                raise ValueError(f"Invalid catalogue dish {dish['id']}")
            self.dishes[dish["id"]] = dish
            self.menus[dish["restaurant_id"]].append(dish)
        self.cities = sorted({row["city"] for row in self.restaurants.values()})
        self.cuisines = sorted({row["cuisine"] for row in self.restaurants.values()}, key=len, reverse=True)
        self.allergens = {norm(item) for row in self.dishes.values()
                          if isinstance(row["allergens"], list) for item in row["allergens"]}
        self.tracked_allergens = set().union(*(allergen_keys(item) for item in self.allergens))

    def untracked_allergens(self, allergens):
        return [name for name in allergens if not allergen_keys(name) <= self.tracked_allergens]

    @staticmethod
    def read(folder, name):
        direct = Path(folder) / name
        files = [direct] if direct.is_file() else sorted(Path(folder).rglob(name))
        if len(files) != 1:
            raise ValueError(f"Expected one {name} file under {folder}")
        return json.loads(files[0].read_text(encoding="utf-8-sig"))

    @classmethod
    def load(cls, folder):
        return cls(cls.read(folder, "restaurants.json"), cls.read(folder, "dishes.json"))
