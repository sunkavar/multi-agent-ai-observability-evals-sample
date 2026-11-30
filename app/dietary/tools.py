"""The Dietary agent's tool (evaluate_candidates) and the per-request state it writes into."""

import json
import logging
from collections import Counter

from crewai.tools import tool

import services
from constraints import check, constraints
from tool_attributes import set_tool_call_attributes

log = logging.getLogger("bedrock_agentcore.app")  # the AgentCore app's logger, as in main.py


class RequestState:
    """Holds what the tool decided during one invocation; the response is built from it, not from model output."""

    def __init__(self, craving, candidates):
        self.rules = constraints(craving)
        self.candidates = candidates
        self.kept, self.rejected = [], []
        self.error = None
        self.ran = False

    def tools(self):
        state = self

        @tool("evaluate_candidates")
        def evaluate_candidates() -> str:
            """Price every candidate restaurant and check it against the diner's budget, diet and allergens."""
            result = json.dumps(state.evaluate())
            # Report the filtering rules and candidate count as "arguments" for observability
            args = {
                "candidate_count": len(state.candidates),
                "rules": state.rules,
            }
            set_tool_call_attributes(args, result)
            return result

        return [evaluate_candidates]

    def evaluate(self):
        self.kept, self.rejected, self.error = [], [], None
        try:
            prices = services.prices([c["place_id"] for c in self.candidates])
        except Exception:
            log.exception("price lookup failed")
            self.error = "price lookup failed"
            return {"error": self.error}
        self.ran = True
        for c in self.candidates:
            price = prices.get(c["place_id"]) or {}
            reasons = check(c, price, self.rules)
            if reasons:
                self.rejected.append({"place_id": c["place_id"], "name": c.get("name"), "reason": "; ".join(reasons)})
            else:
                self.kept.append({**c, "price_level": price.get("price_level"), "avg_check_usd": price.get("avg_check_usd")})
        reasons = Counter(r for x in self.rejected for r in x["reason"].split("; "))
        return {"kept": len(self.kept), "rejected": len(self.rejected), "reasons": dict(reasons)}

    def result(self):
        if not self.ran and self.error is None:
            self.error = "dietary check did not run"
        unchecked = self.rules["unchecked"]
        if self.error:
            return {"kept": [], "rejected": [], "unchecked": unchecked, "error": self.error}
        return {"kept": self.kept, "rejected": self.rejected, "unchecked": unchecked, "error": None}
