"""The craving the Concierge's chat model passes to the restaurant search (chat.py), merged with the previous turn."""

import re

from pydantic import BaseModel, ConfigDict, Field

CUISINES = ["thai", "sichuan", "mexican", "indian", "korean", "sushi", "ramen", "vietnamese", "steakhouse",
            "italian", "french", "seafood", "mediterranean", "burgers", "vegan"]


class Craving(BaseModel):
    # Extra keys are kept, not dropped: the model sometimes puts `refine` inside the craving (see search.prepare).
    model_config = ConfigDict(extra="allow")
    cuisine: str | None = Field(None, description=f"One of: {', '.join(CUISINES)}; null if any")
    near: str | None = Field(None, description="Las Vegas landmark or area, e.g. 'Caesars', 'the Strip'")
    radius_m: int | None = Field(None, description="Search radius in meters; walkable is about 1200")
    max_price_usd: int | None = Field(None, description="Budget per person in USD, if given")
    diet: list[str] = Field(default_factory=list,
                            description="Every dietary restriction mentioned, e.g. 'vegan', 'vegetarian', 'pescatarian', "
                                        "'gluten-free', 'halal', 'kosher'. Not preferences such as 'healthy' or "
                                        "'light': those go in party_notes")
    allergens: list[str] = Field(default_factory=list,
                                 description="Every allergy mentioned, one short word each, e.g. 'nut', 'shellfish', 'dairy', 'egg'")
    party_notes: str | None = Field(None, description="Preferences and context that aren't a cuisine, place, budget, "
                                                      "diet or allergy, e.g. 'healthy', 'light lunch', 'date night'")
    open_now: bool = Field(True, description="false only when this message asks for places whether or not they're "
                                             "open right now (e.g. 'open or not', 'even if closed', 'closed ones "
                                             "too'); otherwise true")


PREFERENCES = {"healthy", "healthier", "light", "lighter", "fresh", "clean", "wholesome", "nutritious", "organic"}
FILLER = {"food", "foods", "option", "options", "meal", "meals", "diet", "stuff", "something", "eating", "eats", "dish",
          "dishes", "choice", "choices", "cuisine", "place", "places", "spot", "lunch", "dinner", "breakfast", "brunch"}
_PARTS = re.compile(r"\s*(?:[,;/&]|\band\b|\bor\b|\bwith\b)\s*", re.IGNORECASE)  # "vegan and healthy" -> 2 parts


# The model doesn't always set open_now from the message, so the message's own words decide it (per message).
ANY_HOURS = re.compile(
    r"\b(open or not|whether or not (it's |they're )?open|(it's |they're )?open or closed|"
    r"no matter (if |whether )?(it's |they're )?open|(even|also) if (it's |they're )?closed|"
    r"(including|and|plus|with) (the )?closed (ones|places)( too)?|closed (ones|places) too|"
    r"regardless of (the )?(opening )?hours)\b", re.IGNORECASE)
OPEN_ONLY = re.compile(r"\b(only (the )?open|open (ones|places) only|(skip|no|not|without|exclude|drop|hide|remove) "
                       r"(the |any )?closed)\b", re.IGNORECASE)


# A request for a list of places; the model doesn't always set list_all.
_PLACES = r"(restaurants?|places?|spots?|options|eateries)"
LIST_ASK = re.compile(
    r"\b(give|show|tell|get|find|send)\s+(me|us)\b[^.?!]{0,30}?\b(all|every)\b[^.?!]{0,25}?\b" + _PLACES + r"\b|"
    r"\b(what|which)\s+are\s+(all|every)\b[^.?!]{0,25}?\b" + _PLACES + r"\b|"
    r"\b(can|could)\s+(i|we)\s+see\s+(all|every)\b[^.?!]{0,25}?\b" + _PLACES + r"\b|"
    r"\blist\b[^.?!]{0,30}?\b(" + _PLACES[1:-1] + r"|them)\b|"  # not "list all the specials"
    r"^\W*(all|every)\s+(the\s+)?([a-z-]+\s+){0,2}" + _PLACES +
    r"\b(?!\s+(we|i|you|they|that|which|was|were|is|are|have|had|look|seem)\b)",  # not "every place we tried"
    re.IGNORECASE)


def asks_for_list(message: str) -> bool:
    """Whether the diner's message asks for a list of places ("all restaurants", "list the places")."""
    return bool(LIST_ASK.search((message or "").replace("\u2019", "'")))


def with_hours_asked(craving: dict, message: str) -> dict:
    """The craving with open_now as the message asks ("open or not", "skip the closed ones"), else as the model set it."""
    text = (message or "").replace("\u2019", "'").replace("\u2018", "'")
    if OPEN_ONLY.search(text):
        return {**craving, "open_now": True}
    if ANY_HOURS.search(text):
        return {**craving, "open_now": False}
    return craving


def preferences_out_of_diet(craving: dict) -> dict:
    """The craving with preference words ("healthy") moved from diet to party_notes; restrictions stay in diet."""
    diet, prefs = [], []
    for value in craving.get("diet") or []:
        if not set(re.findall(r"[a-z]+", str(value).lower())) & PREFERENCES:
            diet.append(value)
            continue
        for part in _PARTS.split(str(value)):  # each part keeps its other words: "healthy gluten-free" -> "gluten-free"
            words = [(w, w.lower().strip(".!?()\"'")) for w in part.split()]
            prefs += [k for k in dict.fromkeys(k for _, k in words) if k in PREFERENCES and k not in prefs]
            rest = " ".join(w for w, k in words if k not in PREFERENCES | FILLER)
            if rest:
                diet.append(rest)
    if not prefs:
        return craving
    notes = [craving["party_notes"]] if craving.get("party_notes") else []
    noted = set(re.findall(r"[a-z]+", " ".join(notes).lower()))  # whole words: "light" isn't in "delightful"
    notes += [p for p in prefs if p not in noted]
    return {**craving, "diet": diet, "party_notes": ", ".join(notes)}
