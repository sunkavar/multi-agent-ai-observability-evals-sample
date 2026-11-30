"""The diner's constraints the Dietary agent checks (budget, diet, allergens), and how a restaurant is checked
against them."""

import logging
import re

log = logging.getLogger("bedrock_agentcore.app")  # the AgentCore app's logger, as in main.py

# diet -> (diet_tags that satisfy it, rejection reason)
DIETS = {
    "pescatarian": ({"vegetarian-options", "vegan", "vegan-options"}, "no vegetarian or seafood options"),
    "vegan": ({"vegan", "vegan-options"}, "no vegan options"),
    "vegetarian": ({"vegetarian-options", "vegan", "vegan-options"}, "no vegetarian options"),
    "gluten-free": ({"gluten-free-options"}, "no gluten-free options"),
    "halal": ({"halal"}, "not halal"),
}
# diet -> cuisines that satisfy it without a diet tag: a pescatarian eats fish
DIET_CUISINES = {"pescatarian": {"seafood", "sushi"}}
# allergen -> (allergens_handled tag that makes it safe, rejection reason)
ALLERGENS = {
    "nut": ("nut-free-kitchen", "no nut-free kitchen"),
    "shellfish": ("shellfish-free", "not shellfish-free"),
    "dairy": ("dairy-free-options", "no dairy-free options"),
}


# Free-text words to rules, whichever list they were filed under ("gluten" in allergens is the gluten-free diet).
KEYWORDS = [
    ("diet", "vegan", ["vegan"]),
    ("diet", "vegetarian", ["vegetarian", "veggie"]),
    ("diet", "pescatarian", ["pescatarian", "pescetarian"]),
    ("diet", "gluten-free", ["gluten", "celiac", "coeliac"]),
    ("diet", "halal", ["halal"]),
    ("allergens", "nut", ["nut", "peanut", "almond", "cashew", "walnut", "pecan", "hazelnut", "pistachio"]),
    ("allergens", "shellfish", ["shellfish", "shrimp", "prawn", "crab", "lobster"]),
    ("allergens", "dairy", ["dairy", "milk", "lactose"]),
]


def _tokens(value):
    """Whole words, singular: "Tree nuts" -> {"tree", "nut"}. Whole words keep "coconut" from matching "nut"."""
    return {t[:-1] if t.endswith("s") and len(t) > 3 else t for t in re.findall(r"[a-z]+", str(value).lower())}


def _rule_for(value):
    tokens = _tokens(value)
    for field, key, words in KEYWORDS:
        if tokens & set(words):
            return field, key
    return None


def constraints(craving):
    """The checkable constraints in a craving, plus the values no rule covers (`unchecked`)."""
    found = {"diet": set(), "allergens": set()}
    unchecked = []
    for value in (craving.get("diet") or []) + (craving.get("allergens") or []):
        rule = _rule_for(value)
        if rule:
            found[rule[0]].add(rule[1])
        elif str(value) not in unchecked:
            log.warning("no rule for constraint: %s", value)
            unchecked.append(str(value))
    return {"max_price_usd": craving.get("max_price_usd"), "diet": sorted(found["diet"]),
            "allergens": sorted(found["allergens"]), "unchecked": unchecked}


def check(candidate, price, rules):
    """Reasons this candidate breaks the rules (empty when it fits)."""
    reasons = []
    budget = rules["max_price_usd"]
    if budget is not None:
        if price.get("avg_check_usd") is None:
            reasons.append("no current price")
        elif price["avg_check_usd"] > budget:
            reasons.append(f"over the ${budget} budget")
    tags = set(candidate.get("diet_tags") or [])
    cuisine = candidate.get("cuisine") or []
    cuisines = {str(c).lower() for c in ([cuisine] if isinstance(cuisine, str) else cuisine)}
    for diet in rules["diet"]:
        ok_tags, reason = DIETS[diet]
        if not tags & ok_tags and not cuisines & DIET_CUISINES.get(diet, set()):
            reasons.append(reason)
    handled = set(candidate.get("allergens_handled") or [])
    for allergen in rules["allergens"]:
        tag, reason = ALLERGENS[allergen]
        if tag not in handled:
            reasons.append(reason)
    return reasons
