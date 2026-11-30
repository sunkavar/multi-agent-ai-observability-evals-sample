# Concierge agent

The diner-facing agent (LangGraph on AgentCore Runtime): it chats with the diner and searches for places through the
other agents. `main.py` is a small `StateGraph`: the graph and its three nodes, short enough to read in one screen,
with the details in `chat_model.py` (the two streamed chat model calls), `search.py` (the search), `answer.py` (how a
turn ends: the final event, the cards, the follow-up chips) and `state.py` (the graph's state and its checkpointer):

- `converse`: the chat model (Claude Haiku 5.5, through the Bedrock Guardrail when `GUARDRAIL_ID` is set, which checks
  the reply as it streams) reads the
  message with the conversation so far (`chat.py`: the instructions with the current Las Vegas day and time, the last
  20 messages and the craving the diner has
  given; the newest message comes after a one-line reminder to search when it asks for places, the rule the model
  most often skipped). It answers (questions about the places it suggested, small talk, a question back), or calls its one tool,
  `search_restaurants`, with the whole craving so far (`Craving` in `craving.py`) and `refine` (cheaper, closer,
  different, broaden). `search.plan` turns that into the search to run: the budget or radius "cheaper" and "closer"
  set, the places kept out.
- `search` runs it under an INTERNAL span `execute_tool search_restaurants` (`search.run` in `search.py`), four steps
  one after another:
  - `find` calls the Finder runtime (`subagents.py`: `InvokeAgentRuntime` in AWS, `FINDER_URL` locally) inside an INTERNAL span `invoke finder` (the AWS SDK's span under it draws the service-map edge).
  - `dietary` calls the Dietary runtime the same way (`DIETARY_URL` locally, span `invoke dietary`) and keeps only the candidates that fit the budget, diet and allergens.
  - `recommend` calls recommendation-svc `POST /recommendations` (`services.py`), which invokes the Recommender agent (it ranks the kept places and writes a pitch) and saves the picks. Its picks are checked against `kept` again. If it fails, times out or reports an `error`, the picks are the first 3 kept places. Constraints the Dietary agent couldn't check are left out of the craving sent to the Recommender.
  - `dishes` calls the Menu runtime (`MENU_URL` locally, span `invoke menu`) with the picks and the craving, and adds
    each pick's `dish` (`name`, `price_usd`, `image_url`, `why`): one dish to try there, with its photo. It is
    optional: if the Menu agent fails, times out or the turn budget is spent, the picks stand without dishes.

  A search that fails, finds nothing open or nothing that fits stops early with a message saying why (the Finder or
  Dietary step's).
- `respond`: the chat model replies to the search's result (the picks with their details and dish, the Recommender's
  pitch, what couldn't be checked; or the message saying why nothing fits). If that call fails, is blocked, or less
  than 4 s of the turn budget is left, the reply is the Recommender's pitch (with "One thing I couldn't check for you:
  egg...") or the search's message.

The chat model's text goes to the page as it's written, as `delta` events (see "Concierge request and response" in
`docs/reference.md`); the `final` event has the cleaned-up reply.

**The same search again** gets different picks: the demo's simulated hallucination, an answer that contradicts the
last one as confidently. A search with the same criteria as an earlier one in the chat (cuisine, area, budget,
radius, diet and allergens, in whatever words; `search.fingerprint`), and no "cheaper", "closer", "different"
or "anything", offers the Recommender only the places not picked before (shuffled; topped up with earlier ones, never
the last top pick, to have two). It pitches them as the best, as usual. Always on; `vegaseats.search.inconsistent` and
`vegaseats.search.repeat_count` (how many earlier searches of the session had the same criteria and found places) mark
it on the request span, when it got other picks (not when the search ended early). The area is compared without case, extra spaces or a leading "the". The chat
keeps its last 10 searches (`searches`).

The conversation (`history`: the diner's and the Concierge's messages and each search call with its result) and the
craving the diner gave (`diner_craving`, without a budget or radius the app set for "cheaper" or "closer") are kept
with the rest of the state between turns.

Request: `{"prompt": str, "userId": str, "sessionId": str}`. Response: `{"events": [{"type": "progress", "label"}, ..., {"type": "final", "answer", "picks": [{"place_id", "name", "rank", "score", "dish"}]}]}` (`score` is missing in the fallback list, and
`dish` is missing for a pick the Menu agent found no dish for).

Conversation state is checkpointed per `thread_id = sessionId` and `actor_id = userId` in AgentCore Memory (`MEMORY_CONCIERGEMEMORY_ID`, set by the Agents stack). Without that variable (locally), state is kept in process memory.

To run it locally next to the other agents, see [docs/local.md](../../docs/local.md).
