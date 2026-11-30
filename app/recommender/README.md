# Recommender agent

Ranks the places the Dietary agent kept and writes the pitch (Strands TypeScript on AgentCore Runtime, Container
build). recommendation-svc invokes it (`POST /recommendations`, called by the Concierge last) and saves the picks.

- One Strands agent with one tool, `submit_picks(picks, pitch)`. The model scores each place from 0 to 1 for the
  craving (distance, rating, spice match, price fit, and `party_notes` such as "cheaper"), picks the best 2-3 and
  writes a 2-4 sentence plain-text pitch. The tool keeps only `place_id`s that are in `kept` (unknown or repeated
  ones are dropped), ranks them 1..n (at most 3) and takes the names from `kept`. Saving is recommendation-svc's
  job, so the agent makes no service call.
- The response is built from what the tool received (the Finder's RequestState pattern). If the model doesn't call
  the tool, it is asked once more; after that, `error` is set and the Concierge falls back to a plain list.
- `context.ts` puts `user.id`/`session.id` on the current span and in baggage (the TypeScript copy of
  `app/*/context.py`).
- `model/load.ts` reads `MODEL_ID`.

Request: `{"craving": {...}, "kept": [Dietary kept places], "userId", "sessionId"}`.
Response: `{"picks": [{"place_id", "name", "rank", "score"}], "pitch": str, "error": str|null}`.
The handler is a plain async function, so the runtime answers with one JSON body (`application/json`), whatever
the `Accept` header asks for.

The Dockerfile compiles the TypeScript and starts the app under ADOT for Node as an ES module:
`node --import @aws/aws-distro-opentelemetry-node-autoinstrumentation/register
--experimental-loader=@opentelemetry/instrumentation/hook.mjs dist/main.js`. ADOT exports the Strands spans
(`invoke_agent Recommender`, `chat`, `execute_tool submit_picks`), and copies the baggage keys in
`OTEL_BAGGAGE_SPAN_ATTRIBUTE_KEYS` onto every span. Dependencies are pinned in `package.json` and
`package-lock.json`; `@modelcontextprotocol/client` is there only because `@strands-agents/sdk` imports it.

To run it locally next to the other agents, see [docs/local.md](../../docs/local.md).
