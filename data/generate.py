"""Generate the synthetic VegasEats restaurant snapshot and the restaurants' menus.

Every restaurant here is fictional: names, ratings, prices and hours are generated.
Coordinates fall inside real Las Vegas neighborhoods so prompts like "near the Strip"
or "walkable from Caesars" resolve to plausible places. Each restaurant gets three dishes
from data/dishes.py, written to menus.json. The output is deterministic.

Run from the repo root:  python3 data/generate.py
"""

import json
import random
import re
import unicodedata
from pathlib import Path

from dishes import DISHES

SEED = 20261010
COUNT = 150
OUT = Path(__file__).with_name("restaurants.json")
MENUS_OUT = Path(__file__).with_name("menus.json")
MENU_SIZE = 3
# A restaurant's own dish in place of a catalog one: {place_id: {catalog dish name: (name, description, price in USD,
# spice level, diet tags, contains)}}. The price is the menu's, not scaled by the price level. Velvet Omakase had the
# same Omakase Nigiri Set as Boulevard Omakase, so two sushi picks often showed the same dish and photo.
MENU_OVERRIDES = {
    "vx_d5db70db": {  # Velvet Omakase
        "Omakase Nigiri Set": ("Chirashi Bowl",
                               ("sushi rice topped with tuna, salmon, sweet shrimp, octopus, squid, salmon roe and "
                                "tamago, with shiso and wasabi"),
                               45, 0, [], ["shellfish"]),
    },
}
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]

# name: (center lat, center lng, spread in degrees, relative weight)
NEIGHBORHOODS = {
    "Center Strip": (36.1147, -115.1728, 0.006, 30),
    "South Strip": (36.0980, -115.1730, 0.006, 20),
    "North Strip": (36.1290, -115.1660, 0.006, 15),
    "Downtown": (36.1699, -115.1440, 0.005, 20),
    "Chinatown": (36.1262, -115.1990, 0.006, 25),
    "Arts District": (36.1588, -115.1525, 0.004, 15),
}

# cuisine: (spice level 0-3, price levels to pick from, name nouns, P(vegan-options), P(gluten-free))
CUISINES = {
    "thai": (3, [1, 2, 2, 3], ["Thai Kitchen", "Thai Street Food", "Noodle House"], 0.6, 0.4),
    "sichuan": (3, [1, 2, 2, 3], ["Sichuan House", "Chili Pepper Bistro", "Hot Pot"], 0.4, 0.2),
    "mexican": (2, [1, 1, 2, 3], ["Taqueria", "Cantina", "Mezcaleria"], 0.5, 0.6),
    "indian": (3, [1, 2, 2, 3], ["Tandoor", "Curry House", "Masala Kitchen"], 0.7, 0.5),
    "korean": (2, [2, 2, 3], ["Korean BBQ", "Kimchi House", "Soju Bar"], 0.3, 0.3),
    "sushi": (0, [2, 3, 3, 4], ["Sushi Bar", "Omakase", "Hand Roll Bar"], 0.3, 0.5),
    "ramen": (1, [1, 2, 2], ["Ramen Shop", "Ramen Bar"], 0.3, 0.1),
    "vietnamese": (1, [1, 1, 2], ["Pho House", "Banh Mi Shop"], 0.5, 0.6),
    "steakhouse": (0, [3, 4, 4], ["Steakhouse", "Chophouse", "Prime Grill"], 0.1, 0.7),
    "italian": (0, [2, 3, 3, 4], ["Trattoria", "Osteria", "Pizzeria"], 0.4, 0.4),
    "french": (0, [3, 4], ["Bistro", "Brasserie"], 0.2, 0.3),
    "seafood": (0, [2, 3, 4], ["Oyster Bar", "Seafood Shack", "Fish House"], 0.1, 0.6),
    "mediterranean": (1, [1, 2, 3], ["Mezze Bar", "Grill", "Kitchen"], 0.8, 0.6),
    "burgers": (0, [1, 1, 2], ["Burger Joint", "Burger Bar"], 0.4, 0.3),
    "vegan": (1, [1, 2, 2, 3], ["Plant Kitchen", "Green Table", "Vegan Diner"], 1.0, 0.6),
}

# Prefixes chosen to read as fictional; combined with the cuisine noun.
PREFIXES = [
    "Neon", "Desert", "Silver", "Velvet", "Copper", "Midnight", "Mojave", "Jackpot",
    "Lucky", "Sunset", "High Roller", "Golden Hour", "Red Rock", "Paradise Road",
    "Starlight", "Boulevard", "Canyon", "Mirage Lane", "Ace", "Twin Palms",
]

AVG_CHECK = {1: (12, 20), 2: (20, 40), 3: (40, 80), 4: (80, 200)}
# Dish prices in dishes.py are for price level 2.
DISH_PRICE_FACTOR = {1: 0.8, 2: 1.0, 3: 1.4, 4: 2.0}
# The restaurant's allergens_handled entry that rules out dishes containing an allergen.
EXCLUDES = {"shellfish-free": "shellfish", "nut-free-kitchen": "nuts"}
# The restaurant's diet tag or allergens_handled entry that needs at least one dish like this on the menu.
NEEDS = {
    "vegan-options": lambda dish: "vegan" in dish[4],
    "vegetarian-options": lambda dish: "vegetarian" in dish[4],
    "gluten-free-options": lambda dish: "gluten-free" in dish[4],
    "dairy-free-options": lambda dish: "dairy" not in dish[5],
}

# Hours patterns: (weight, [open, close]) - close <= open means it closes after midnight.
HOURS_PATTERNS = [
    (40, ["11:00", "22:00"]),
    (25, ["17:00", "23:00"]),
    (15, ["12:00", "02:00"]),
    (10, ["07:00", "15:00"]),
    (10, ["00:00", "00:00"]),  # open 24 hours (casino cafes)
]


def pick_weighted(rng, items):
    total = sum(weight for weight, _ in items)
    roll = rng.uniform(0, total)
    for weight, value in items:
        roll -= weight
        if roll <= 0:
            return value
    return items[-1][1]


def make_hours(rng):
    span = pick_weighted(rng, HOURS_PATTERNS)
    closed_monday = span != ["00:00", "00:00"] and rng.random() < 0.2
    return {day: ([] if (day == "mon" and closed_monday) else [list(span)]) for day in DAYS}


def make_restaurant(rng, used_names):
    neighborhood = pick_weighted(rng, [(w, n) for n, (_, _, _, w) in NEIGHBORHOODS.items()])
    lat0, lng0, spread, _ = NEIGHBORHOODS[neighborhood]
    cuisine = rng.choice(sorted(CUISINES))
    spice, levels, nouns, p_vegan, p_gf = CUISINES[cuisine]

    name = f"{rng.choice(PREFIXES)} {rng.choice(nouns)}"
    while name in used_names:
        name = f"{rng.choice(PREFIXES)} {rng.choice(nouns)}"
    used_names.add(name)

    price_level = rng.choice(levels)
    low, high = AVG_CHECK[price_level]

    diet_tags = []
    if cuisine == "vegan":
        diet_tags.append("vegan")
    elif rng.random() < p_vegan:
        diet_tags.append("vegan-options")
    if cuisine == "vegan" or rng.random() < min(1.0, p_vegan + 0.2):
        diet_tags.append("vegetarian-options")
    if rng.random() < p_gf:
        diet_tags.append("gluten-free-options")
    if cuisine in {"mediterranean", "indian"} and rng.random() < 0.4:
        diet_tags.append("halal")

    allergens = [a for a, p in [("nut-free-kitchen", 0.15), ("shellfish-free", 0.3), ("dairy-free-options", 0.4)]
                 if rng.random() < p]
    if cuisine in {"seafood", "sushi"} and "shellfish-free" in allergens:
        allergens.remove("shellfish-free")

    secondary = [] if rng.random() < 0.8 else [rng.choice([c for c in sorted(CUISINES) if c != cuisine])]

    return {
        "place_id": f"vx_{rng.getrandbits(32):08x}",
        "name": name,
        "cuisine": [cuisine, *secondary],
        "neighborhood": neighborhood,
        "lat": round(lat0 + rng.uniform(-spread, spread), 6),
        "lng": round(lng0 + rng.uniform(-spread, spread), 6),
        "price_level": price_level,
        "avg_check_usd": rng.randint(low, high),
        "spice_level": spice,
        "rating": round(rng.uniform(3.6, 4.9), 1),
        "diet_tags": diet_tags,
        "allergens_handled": allergens,
        "hours": make_hours(rng),
    }


def slug(text):
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")


def make_menu(restaurant):
    """Three dishes of the restaurant's main cuisine that fit its diet tags and allergens."""
    # A generator of its own per restaurant, so menus don't change the restaurants.
    rng = random.Random(f"{SEED}-{restaurant['place_id']}")
    cuisine = restaurant["cuisine"][0]
    excluded = {EXCLUDES[a] for a in restaurant["allergens_handled"] if a in EXCLUDES}
    candidates = [d for d in DISHES[cuisine] if not excluded & set(d[5])]
    rng.shuffle(candidates)

    picked = []
    for fits in (NEEDS[t] for t in restaurant["diet_tags"] + restaurant["allergens_handled"] if t in NEEDS):
        if not any(fits(d) for d in picked):
            picked += [d for d in candidates if fits(d) and d not in picked][:1]
    picked += [d for d in candidates if d not in picked][:MENU_SIZE - len(picked)]

    factor = DISH_PRICE_FACTOR[restaurant["price_level"]]
    overrides = MENU_OVERRIDES.get(restaurant["place_id"], {})
    dishes = []
    for dish in picked:
        own = overrides.get(dish[0])
        name, description, price, spice, tags, contains = own or dish
        dishes.append({
            "dish_id": slug(name),
            "name": name,
            "description": description[0].upper() + description[1:] + ".",
            "price_usd": price if own else max(3, round(price * factor)),
            "spice_level": spice,
            "diet_tags": tags,
            "contains": contains,
            "image": f"dishes/{cuisine}/{slug(name)}.jpg",
        })
    return dishes


def main():
    rng = random.Random(SEED)
    used_names = set()
    restaurants = [make_restaurant(rng, used_names) for _ in range(COUNT)]
    OUT.write_text(json.dumps(restaurants, indent=2) + "\n")
    print(f"Wrote {len(restaurants)} restaurants to {OUT}")

    menus = {r["place_id"]: make_menu(r) for r in restaurants}
    MENUS_OUT.write_text(json.dumps(menus, indent=2, ensure_ascii=False) + "\n")
    print(f"Wrote {sum(map(len, menus.values()))} dishes to {MENUS_OUT}")


if __name__ == "__main__":
    main()
