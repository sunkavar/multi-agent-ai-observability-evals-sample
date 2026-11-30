"""Distance math and landmark lookup for "near X" searches."""

import json
import math
import os
import re
from pathlib import Path

LANDMARKS_PATH = Path(os.environ.get("LANDMARKS_PATH", "/app/landmarks.json"))
_LANDMARKS = json.loads(LANDMARKS_PATH.read_text())
_EARTH_RADIUS_M = 6_371_000


def distance_m(lat1, lng1, lat2, lng2):
    """Great-circle distance in meters (haversine)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * _EARTH_RADIUS_M * math.asin(math.sqrt(a))


_WORDS = re.compile(r"[a-z0-9]+")
_STOPWORDS = {"the", "near", "a", "an", "of", "on", "in", "at", "to", "from"}


def _tokens(text):
    return [w for w in _WORDS.findall(text.lower()) if w not in _STOPWORDS]


def resolve_landmark(text):
    """Return {"name", "lat", "lng"} for the landmark whose name or alias best matches `text`, or None.

    A candidate matches when all of its words appear in the query; the longest match wins, so
    "near caesars on the strip" resolves to Caesars Palace rather than the Strip.
    """
    words = set(_tokens(text))
    best = None  # (length of matched candidate, landmark name)
    for name, info in _LANDMARKS.items():
        for candidate in [name, *info["aliases"]]:
            cand = _tokens(candidate)
            if cand and set(cand) <= words and (best is None or len(" ".join(cand)) > best[0]):
                best = (len(" ".join(cand)), name)
    if best is None:
        return None
    info = _LANDMARKS[best[1]]
    return {"name": best[1], "lat": info["lat"], "lng": info["lng"]}
