# Dietary agent

Checks the Finder's candidates against the diner's budget, diet and allergens (CrewAI on AgentCore Runtime,
brought as our own container). The Concierge calls it after the Finder.

- One CrewAI agent with one tool, `evaluate_candidates()`. The tool gets current prices from pricing-svc
  (`POST /prices/batch`) and applies the rules below. The agent only writes a one-line summary, which is logged;
  the response is built from the tool's results.
- Budget: `avg_check_usd <= max_price_usd` when a budget is given (no current price fails it).
- Diet (`diet_tags`): `vegan` needs `vegan` or `vegan-options`; `vegetarian` needs `vegetarian-options` or `vegan*`;
  `gluten-free` needs `gluten-free-options`; `halal` needs `halal`.
- Allergens (`allergens_handled`): `nut` needs `nut-free-kitchen`, `shellfish` needs `shellfish-free`, `dairy` needs
  `dairy-free-options`.
- A value is matched to a rule whichever list it is in ("gluten" under allergens is the gluten-free rule, "nut-free"
  under diet the nut rule). Values no rule covers (e.g. "egg", "sesame") are returned in `unchecked`, and the
  Concierge tells the diner it couldn't check them.

Request: `{"craving": {"max_price_usd", "diet": [...], "allergens": [...]}, "candidates": [Finder candidates], "userId", "sessionId"}`.
Response: `{"kept": [candidate + {"price_level", "avg_check_usd"}], "rejected": [{"place_id", "name", "reason"}], "unchecked": [str], "error": str|null}`.
`error` is set when pricing-svc can't be reached or the tool didn't run.

The model is `bedrock/<MODEL_ID>` (CrewAI's native Bedrock provider). ADOT traces the crew, agent, tool and model
calls with no extra code; the Dockerfile sets `CREWAI_DISABLE_TELEMETRY=true` and `CREWAI_TRACING_ENABLED=false`
so CrewAI's own telemetry stays off.

To run it locally next to the other agents, see [docs/local.md](../../docs/local.md).
