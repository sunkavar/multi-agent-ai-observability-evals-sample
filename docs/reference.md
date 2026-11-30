# VegasEats developer reference

Details behind the [README](../README.md): how the agents, services, chat page and telemetry work, and other
ways to run them. [docs/local.md](local.md) covers running it locally and [docs/deploy/](deploy/README.md) deploying it.

## Data

`data/restaurants.json` holds about 150 **fictional** restaurants placed in real Las Vegas
neighborhoods. Regenerate it with `python3 data/generate.py` (the output is deterministic).
`data/landmarks.json` maps about 40 Las Vegas landmarks (resorts, venues, the airport, areas) and their aliases to
coordinates, for "near X" searches. The coordinates are from [Wikidata](https://www.wikidata.org/) (CC0; each entry
keeps its item ID in `wikidata`), except for the areas (the Strip, Chinatown, the Arts District), whose center we
picked. A query matches a landmark when all the words of its name or an alias appear in it; the longest match wins
("Mandalay Bay Convention Center" over "convention center"). A place that isn't listed gets "I don't know where
that is": the traffic generator asks for one (the Hoover Dam) on purpose.

`data/menus.json` gives each restaurant three fictional dishes from the catalog in `data/dishes.py`, written by the
same `data/generate.py`. Dishes fit the restaurant: a vegan place serves only vegan dishes, one with vegan, vegetarian
or gluten-free options has at least one such dish, one with dairy-free options has at least one dish without dairy,
and a shellfish-free or nut-free kitchen has none with shellfish or nuts. Each dish names its photo (`image`, such as
`dishes/thai/pad-thai-with-shrimp.jpg`, a path in the photo bucket). The photos aren't in the repository: bring your
own, licensed for your use, under those paths.

## Services

hours-svc checks "open now" at the real Las Vegas time (or the request's `at`). Restaurant hours are real-world
(many open at 11:00 or 17:00), so before 11:00 only the breakfast and 24-hour places are open and many asks find
nothing; the Concierge says so.

restaurant-svc's `GET /restaurants/{place_id}/menu` returns `{place_id, name, dishes}`: the restaurant's dishes from
`data/menus.json`, which the Data stack's seed trigger stores with each restaurant (it runs again on the next deploy
after either data file changes). Each
dish names its photo in `image`, a path under `<chat-url>images/`. `GET /restaurants/{place_id}` and the search leave
the menu out.

recommendation-svc stores the picks the Recommender makes: `POST /picks` saves a session and its picks in one
transaction, `GET /picks?userId=...&limit=...` returns a user's picks, newest first (`limit` defaults to 10, at most 50).
`POST /recommendations` is the service calling an agent: it takes the Concierge's Recommender payload (`craving`,
`kept` places, `userId`, `sessionId` and this turn's refinements), invokes the Recommender agent (InvokeAgentRuntime,
the runtime ARN from SSM `/vegaseats/<env>/agents/recommender-arn`; `RECOMMENDER_URL` for a local agent), saves the
picks and returns `{picks, pitch, saved, error}`. A failed save still returns the picks; a failed or empty agent answer
is a 502. The Concierge's recommendation step calls it, so the trace shows a service calling an agent:
`POST /recommendations` → `invoke recommender` → the Recommender's spans. HTTP spans of calls to the services are
named after the route (`POST /recommendations`, `GET /restaurants/{place_id}/menu`), on both the caller's and the
service's side; the caller's span also has the route in `url.template`.
Locally the stand-in keeps the picks in memory. In AWS it uses Aurora PostgreSQL Serverless v2 (the `VegasEats-<env>-Database`
stack), which scales to zero when idle, so the first request after a pause can take 15 seconds or more; until the
database is up the service answers 503 and `/picks/health` stays healthy. It pauses after 5 idle minutes. Right after a
pause, `POST /recommendations` waits 5 s for the save, then answers with the picks while the save finishes in the
background (the diner still gets the picks; a save that later fails is logged). To keep it awake, deploy the Database stack with `-c auroraAutoPauseMinutes=720` (5 to 1440) so it stays
awake for up to 12 hours without traffic; pass it on every later Database deploy too, or it goes back to 5 minutes.

## The local stand-in services

`scripts/local/services.py` stands in for the four services when you run locally: one port (the services port, 18086 by
default; see "Local ports" below) with the
same paths as the ALB in AWS (`/restaurants`, `/hours`, `/prices`, `/picks`, `/recommendations`), serving
`data/restaurants.json` and `data/menus.json` from memory with the services' own search and opening-hours code. `scripts/run-local.sh`
starts it when nothing answers on the services port; to try it on its own:

```bash
uv run -q --no-project --python 3.12 --with tzdata python scripts/local/services.py &   # :18086
curl "localhost:18086/restaurants/search?cuisine=thai&near=the%20strip"
curl "localhost:18086/restaurants/<place_id from data/restaurants.json>/menu"
curl -s -X POST localhost:18086/hours/batch -H 'Content-Type: application/json' -d '{"place_ids":["<place_id from data/restaurants.json>"]}'
curl -s -X POST localhost:18086/prices/batch -H 'Content-Type: application/json' -d '{"place_ids":["<place_id from data/restaurants.json>"]}'
curl -s -X POST localhost:18086/picks -H 'Content-Type: application/json' -d '{"userId":"u1","sessionId":"s1","picks":[{"place_id":"p1","name":"Example","rank":1,"score":0.9,"pitch":"Great ramen."}]}'
curl -s "localhost:18086/picks?userId=u1&limit=10"
```

It has no spans of its own and no DynamoDB, Java or Postgres, so local traces show the agents' calls to these paths
but not the services' spans. To change a service's code, deploy it to your account (`scripts/deploy.sh services`) and
try it there.

## Local agents with the real services

`scripts/run-cloud.sh` runs the agents locally against the services deployed in your account instead of the
stand-in. It opens the tunnel on the services port (18086 by default; `scripts/local/tunnel.sh`): it reads
`/vegaseats/<env>/services-url` and `/vegaseats/<env>/local-tunnel-instance-id` from SSM, checks that the tunnel
instance is online in Systems Manager, and runs `aws ssm start-session` with `AWS-StartPortForwardingSessionToRemoteHost`
from `localhost:18086` to the internal ALB on port 80. It waits for `/restaurants/health` through it, never falls back
to the stand-in (a tunnel that drops never turns into stand-in answers), and closes it with the agents.

It needs the Network stack deployed with `-c localTunnel=true` ([docs/local.md](local.md#the-tunnel-instance)), the Session Manager plugin,
and credentials with `ssm:StartSession`; `VEGASEATS_ENV` and `VEGASEATS_REGION` work as in `scripts/deploy.sh` (the
local scripts give the agents that region as `AWS_REGION`, whatever your shell has). Each missing piece stops it with
a message naming what to do. When an IDE starts the agents with credentials that can't use SSM, give the tunnel your
own profile, or open it yourself:

```bash
scripts/run-cloud.sh --tunnel-profile <your profile>            # the IDE's start command: the tunnel uses the profile
# or
AWS_PROFILE=<your profile> scripts/run-cloud.sh --tunnel-only   # terminal: wait for "Port 18086 opened"
scripts/run-local.sh                                            # the IDE's start command
```

With `--tunnel-profile`, only the tunnel drops the credentials in the environment (which would win over a profile)
and uses the profile from `~/.aws` on that machine; the agents keep the IDE's.

In this mode recommendation-svc invokes the **deployed** Recommender (the local one is started but not called), and
the picks go to the account's Aurora. The services' and the deployed Recommender's spans go to the account. The local
agents' spans go where their OpenTelemetry settings send them: with the defaults from `agentcore/agentcore.json`
(ADOT with `AGENT_OBSERVABILITY_ENABLED=true`) that is the same account, so a turn is one trace there; under the Omni
IDE extension they go to its local collector, and the trace has the same ID on both sides.

## Pinned service dependencies

restaurant-svc and hours-svc install from a fully pinned `requirements.txt` with hashes, generated for Python 3.12
(the Dockerfile base image) from the ranges in `requirements.in`. To upgrade or change a dependency, edit
`requirements.in` and regenerate (uv is the only tool needed):

```bash
for svc in restaurant-svc hours-svc; do
  (cd services/$svc && uv pip compile requirements.in -o requirements.txt --generate-hashes --universal --python-version 3.12)
done
```

Commit both files, then redeploy the Services stack.

## Request context

Agents send `x-vegaseats-user-id` and `x-vegaseats-session-id` on every service call. Each service puts them
on the current span as `user.id` and `session.id`, so a trace can be tied back to a user and session. In the agents the IDs also travel as OpenTelemetry baggage, and `OTEL_BAGGAGE_SPAN_ATTRIBUTE_KEYS=user.id,session.id` makes ADOT copy them onto every span.

The IDs come from the request (`userId`, `sessionId`), which the chat page always sends. A request without `userId`,
such as an IDE's test panel that sends only a prompt, gets `local-dev` from the local scripts; a deployed
Concierge without it uses `anonymous`.

## Resource attributes

Every component (the 4 services, chat-api and the 5 agents) sets `service.namespace=vegaseats` and
`deployment.environment=vegaseats` (also `deployment.environment.name`) in `OTEL_RESOURCE_ATTRIBUTES`, so Omni's Context
Graph groups them as one application even in an account with other apps. The value is `OTEL_APP_ATTRIBUTES` in
`infra/lib/config.ts`, which the Agents stack (`infra/lib/agents-stack.ts`) also uses. The agents get it as
`VEGASEATS_RESOURCE_ATTRIBUTES`, not `OTEL_RESOURCE_ATTRIBUTES`: AgentCore puts each runtime's identity (`service.name`,
log group, runtime ARN) in `OTEL_RESOURCE_ATTRIBUTES`, and a runtime env var of that name replaces it, which turns every
agent into `unknown_service`. Each agent's Dockerfile appends ours to AgentCore's value before ADOT starts. Local runs
(`scripts/run-local.sh`, `scripts/run-cloud.sh`) use `deployment.environment=local`.

## Business attributes

Besides `user.id` and `session.id`, each agent tags its request span (the `POST /invocations` span) with what it
decided, set with the OpenTelemetry API behind a guarded import. Each agent keeps them in one block marked
`VegasEats business attributes` in its `main.py` / `main.ts`. A value that is `None` is skipped.

| Agent | Attributes |
|---|---|
| Concierge | on a turn that searched, the craving it searched with: `vegaseats.craving.cuisine`, `vegaseats.craving.max_price_usd` (the app's limit on "cheaper"), `vegaseats.craving.diet` (comma-joined); `vegaseats.guardrail.action` (`INTERVENED` when the Bedrock Guardrail blocked the turn); `vegaseats.search.call_id` and `vegaseats.search.picks` (on a turn that searched: its tool call ID and how many picks it returned); `vegaseats.search.inconsistent` and `vegaseats.search.repeat_count` (on a turn that searched: whether it repeated an earlier search of the session and got other picks, an inconsistent answer, and how many earlier searches of the session had the same criteria and found places) |
| Finder | `vegaseats.candidates.count` |
| Dietary | `vegaseats.kept.count`, `vegaseats.rejected.count` |
| Recommender | `vegaseats.picks.count` |

chat-api tags its request span (the Lambda's SERVER span, named after the function) with `vegaseats.entry.source` when the browser came from a link with
`?src=<name>` (the QR code uses `src=qr`); count distinct `user.id` values with `source = qr` to see how many people scanned.

## Agents

The agents deploy as the `VegasEats-<env>-Agents` stack of the infra app (`infra/lib/agents-stack.ts`), one
`AWS::BedrockAgentCore::Runtime` per agent from the `aws-cdk-lib` `aws-bedrockagentcore` module:

- `agentcore/agentcore.json` declares the runtimes and their environment variables (including `MODEL_ID`), and the
  Concierge's memory. The Agents stack reads it at synth time, so it stays the one place for those settings; the local
  scripts read it too (`scripts/local/agent.sh`). Its `$schema` points at the published AgentCore JSON schema, for
  editor checks.
- Each image is a CDK Docker asset built from `app/<agent>/` for `linux/arm64`, so deploying needs Docker with arm64
  support (native on Apple silicon and arm64 runners, QEMU elsewhere).
- The stack puts every runtime in VPC mode (the Network stack's private subnets, the Services stack's agent security
  group), sets `SERVICES_URL`, `VEGASEATS_ENV` and `VEGASEATS_RESOURCE_ATTRIBUTES`, and writes each runtime ARN to
  `/vegaseats/<env>/agents/<name>-arn`. Runtime names are `vegaseats_<name>`, which the IAM
  patterns in the Services and Web stacks match.
- It also turns on active tracing for every runtime (the console's Tracing switch) with the `Runtime` construct's
  `tracingEnabled`: a CloudWatch Logs delivery (a `TRACES` delivery source, an `XRAY` destination and the delivery,
  named by CDK after the construct path) sends AgentCore's own span for each invocation, and the agent's spans nest
  under it. With Transaction Search on these spans land in `aws/spans`, next to chat-api's and the services' spans; the
  agents' ADOT spans stay in the runtime log groups (`/aws/bedrock-agentcore/runtimes/…`). The log-delivery service
  needs an X-Ray resource policy to write them: the `Runtime` construct creates one for the stack, with a statement per
  runtime (an account has at most 5 X-Ray resource policies). A runtime takes only one trace delivery source: if tracing was switched on in the
  console, switch it off (or delete those deliveries) before deploying, or the deploy fails with a ConflictException.
- The Network stack turns on Transaction Search (a custom resource that adds the `aws/spans` resource policy and sets
  the X-Ray destination to CloudWatch Logs, and skips each part that is already in place) and picks the AZ pair the
  agents can use (a custom resource that maps AgentCore's supported zone IDs to this account's AZ names). Pin the pair
  with `-c availabilityZones=<az1>,<az2>` to keep an existing VPC's AZs.
- Container builds use the Dockerfiles' Python 3.12 (Node 22 for the Recommender); `runtimeVersion` in
  `agentcore.json` is set to match.
- `app/<agent>/` holds each agent's code. `app/finder` is the Finder (Strands): it calls restaurant-svc and
  hours-svc and returns open-now candidates. `app/dietary` is the Dietary agent (CrewAI): it prices the
  candidates with pricing-svc and keeps those that fit the budget, diet and allergens. `app/recommender` is the
  Recommender (Strands, TypeScript): it ranks the kept places and writes the pitch; recommendation-svc invokes it
  and saves the picks. `app/concierge` is the Concierge (LangGraph): a chat model that keeps the conversation and,
  when the diner wants places, calls its search tool with the craving so far. The search calls the Finder, the Dietary
  agent, recommendation-svc (`POST /recommendations`, which invokes the Recommender) and the Menu agent (a dish to try
  at each pick, with its photo) in turn, and the chat model replies with the result. Questions about the places it
  suggested and small talk are answered from the conversation, without a search. Asking the same search again in a
  chat gets different picks, pitched as confidently: the demo's simulated hallucination (always on; marked
  `vegaseats.search.inconsistent`, see `app/concierge/README.md`).
- The Concierge keeps conversation state in AgentCore Memory (`conciergeMemory`, short-term) through the
  LangGraph checkpointer from `langgraph-checkpoint-aws`: `thread_id` is the session ID and `actor_id` the user
  ID. The Agents stack passes the memory ID as `MEMORY_CONCIERGEMEMORY_ID`; without it (locally) the Concierge keeps
  state in process memory.
- The Concierge calls the Finder, the Dietary agent and the Menu agent with `InvokeAgentRuntime` (ARN from
  `/vegaseats/<env>/agents/<name>-arn`) inside an INTERNAL span `invoke <name>`. The AWS SDK's own span under it
  draws the service-map edge to the agent; the same goes for chat-api's `invoke concierge` and recommendation-svc's
  `invoke recommender`, so each agent appears once in the map. Locally, set `FINDER_URL`, `DIETARY_URL` and `MENU_URL`
  to call the dev servers over HTTP instead. Each call asks for the sub-agent's content type (`application/json` for the Recommender) and reads an
  SSE body only when the response's content type is `text/event-stream`.
- chat-api gives up after 50 s, so the sub-agent calls share a 40 s budget per turn (`app/concierge/subagents.py`):
  each call gets at most 25 s or the time left, and is skipped when less than 3 s is left. The Concierge then
  apologizes within the budget instead of timing out.
- CrewAI's own telemetry is off (`CREWAI_DISABLE_TELEMETRY=true`, `CREWAI_TRACING_ENABLED=false` in
  `app/dietary/Dockerfile`); ADOT traces the crew, agent, tool and model calls.
- The Recommender starts under ADOT for Node as an ES module (`--import .../register` plus the
  `@opentelemetry/instrumentation/hook.mjs` loader, in `app/recommender/Dockerfile`). ADOT for Node honors
  `OTEL_BAGGAGE_SPAN_ATTRIBUTE_KEYS` too, so the Strands TypeScript spans carry `user.id` and `session.id`.

**Finder response shape:**
```json
{
  "candidates": [{...}],
  "searched": {"cuisine": null, "near": null, "radius_m": 2000},
  "error": null
}
```
The `error` field is null unless the search failed (e.g., unknown location), allowing the Concierge to ask for clarification.

**Dietary request and response** (rules in `app/dietary/README.md`):
```json
{"craving": {"max_price_usd": 40, "diet": ["vegan"], "allergens": ["nut"]}, "candidates": [{...}], "userId": "demo-user", "sessionId": "..."}
```
```json
{
  "kept": [{..., "price_level": 2, "avg_check_usd": 23}],
  "rejected": [{"place_id": "vx_...", "name": "...", "reason": "over the $40 budget"}],
  "unchecked": ["egg"],
  "error": null
}
```
`error` is set when pricing-svc can't be reached; the Concierge then apologizes. When nothing is kept, the
search's message says so and names the main rejection reason, and the Concierge's reply passes it on. Constraints the Dietary agent has no rule for
come back in `unchecked`, and the Concierge's reply mentions them (its fallback reply ends with "One thing I couldn't
check for you: egg. It's worth confirming with the restaurant.").

**Recommender request and response** (details in `app/recommender/README.md`). The Concierge sends this to
recommendation-svc `POST /recommendations`, which passes it to the Recommender, saves the picks and adds `saved`:
```json
{"craving": {"cuisine": "thai", "near": "Bellagio", "max_price_usd": 40}, "kept": [{...}], "userId": "demo-user", "sessionId": "..."}
```
```json
{
  "picks": [{"place_id": "vx_...", "name": "...", "rank": 1, "score": 0.95}],
  "pitch": "High Roller Thai Kitchen is your top pick...",
  "error": null
}
```
At most 3 picks, all from `kept`. The pitch is plain text: the Concierge's chat model gets it with the picks, and it
is the reply if the chat model's own reply fails. When the Recommender fails or sets `error`, the picks are the first
kept places.

**Concierge request and response:**
```json
{"prompt": "something spicy near the Strip under $40", "userId": "demo-user", "sessionId": "demo-session-0000000000000000000000002"}
```
```json
{
  "events": [
    {"type": "progress", "agent": "concierge", "label": "Looking for food near the Strip...", "ms": 1800},
    {"type": "progress", "agent": "finder", "label": "Found 3 places open.", "ms": 3100},
    {"type": "progress", "agent": "dietary", "label": "2 of 3 fit your budget and diet.", "ms": 4200},
    {"type": "progress", "agent": "recommender", "label": "Picked 2 places.", "ms": 5400},
    {"type": "progress", "agent": "menu", "label": "A dish to try at 2 places.", "ms": 4500},
    {"type": "progress", "agent": "concierge", "label": "Replied.", "ms": 1300},
    {"type": "final", "answer": "<the Concierge's reply>",
     "picks": [{"place_id": "vx_...", "name": "...", "rank": 1, "score": 0.95, "cuisine": ["thai"],
                "neighborhood": "Center Strip", "rating": 4.6, "avg_check_usd": 33, "distance_m": 900, "open_now": true,
                "dish": {"name": "Green Curry with Tofu", "price_usd": 15, "why": "...",
                         "image_url": "<chat-url>images/dishes/thai/green-curry-with-tofu.jpg"}}],
     "suggestions": ["Something cheaper", "Somewhere closer", "What about sushi instead?"]}
  ]
}
```
The Concierge streams these events as server-sent events (`data: <json>` blocks) while the turn runs, and adds a
`{"type": "step", "agent": "finder", "label": "Searching for open places..."}` event when each agent starts, so the
chat page can show which agent is working. While the chat model writes, its text comes as
`{"type": "delta", "part": "first" | "reply", "text": "..."}` pieces: `first` is the reply to the message (or what it
says before a search), `reply` the reply after a search. The page shows them as they come and replaces them with the
`final` event's `answer`, the cleaned-up reply (also the fallback reply when the chat model's reply failed). A turn
with picks ends with one more piece, `part: "cards"`, holding the picks as markdown (each dish photo, then the same
details the page puts on a card, and the follow-ups): the page skips it and draws its own cards, while a reader that
only sees text (the Omni test panel, the agent span's output) shows the same picks.
Only the `delta` events name their text `text`; step and progress use `label` and the final event uses `answer`, so a
generic AgentCore SSE reader (the Omni test panel), which appends every top-level `text` it sees, streams the reply
once instead of repeating it with the progress lines mixed in. chat-api passes them on (see "Chat page" below). The turn runs in its own thread
with a copy of the request's context (the request span, user and session IDs), and the entrypoint's generator only
reads the events it queues. Each progress event says which agent did the step and how long it took (`ms`). Picks carry the kept place's details
for the chat page's cards. `suggestions` are follow-up messages the page offers as chips, chosen by rules (no model
call): refinements after picks, areas after an unknown location, another cuisine or area when nothing fits, and
example asks when there was nothing to search on. `unchecked` lists the constraints the Dietary agent couldn't check.
When the message is empty or has nothing to search on (e.g., "hi" in a new session), the turn ends with a single
`final` event that asks one question, with `"picks": []`. The stored craving is kept for the next turn. When the
Finder can't be reached, or reports an `error` (e.g., unknown location), the `final` event comes after the
first progress event and either apologizes or asks where to look.

### Run it locally

Two scripts, both run from the repository root:

- `scripts/run-local.sh`: the five agents and the in-memory services stand-in (`scripts/local/services.py`).
- `scripts/run-cloud.sh`: the five agents against the real services in your account (above).

Both take the same options (`--help` lists them):

| Option | What it does |
|---|---|
| `--port <number>` | The Concierge's port (or `VEGASEATS_PORT`). Without either: the port set in the Omni IDE extension for this project (`devServerPort` in `.omni/server-config.json`, in the workspace Omni started the script in or a folder above this repository), else 18081. The others follow it: with 18081, Finder 18082, Dietary 18083, Recommender 18084, Menu 18085, services 18086; `--port 19081` gives 19081-19086. |
| `--stop` | Stop a run left running (the IDE, extension or terminal closed without stopping it): only this demo's processes on those ports. `--stop --dry-run` shows what it would stop. |
| `--tunnel-profile <name>` | `run-cloud.sh` only: open the tunnel with this AWS profile instead of the credentials in the environment (an IDE's); the agents keep theirs. |
| `--tunnel-only` | `run-cloud.sh` only: open the tunnel and hold it. |

Before starting anything, they check every port they need: if one is taken, they say by what and stop, with
`--stop` (an earlier run) or `--port` (another program) as the fix. The helpers they run are in `scripts/local/`:
`run.sh` (the run), `agent.sh` (one agent, with its runtime's `envVars` from `agentcore/agentcore.json`), `ports.sh`,
`services.py` (the stand-in), `tunnel.sh` and `stop.sh`. Agents use Amazon Bedrock with your AWS credentials, so they
need model access in your account, and listen on `127.0.0.1` only.

```bash
scripts/run-local.sh &        # wait for "Ready: ..."
S=local-session-0000000000000000000000001
curl -s localhost:18081/invocations -H 'Content-Type: application/json' \
  -d "{\"prompt\": \"something spicy near the Strip under \$40\", \"userId\": \"local-user\", \"sessionId\": \"$S\"}"
curl -s localhost:18081/invocations -H 'Content-Type: application/json' \
  -d "{\"prompt\": \"actually make it vegan\", \"userId\": \"local-user\", \"sessionId\": \"$S\"}"
curl -s "localhost:18086/picks?userId=local-user&limit=6"   # the picks the Recommender made
curl -s localhost:18082/invocations -H 'Content-Type: application/json' \
  -d '{"craving": {"cuisine": "thai", "near": "the Strip"}, "userId": "local-user", "sessionId": "local-session-0000000000000000000000001"}'
```

Locally there is no AgentCore Memory, so the conversation lasts as long as the Concierge process.

The Menu agent (`app/menu`, Strands Python) picks one dish to try at each of up to three places, with its photo (the
Concierge calls it after the Recommender, and each pick in the answer gets a `dish`): `get_menu` (restaurant-svc `GET
/restaurants/{place_id}/menu`) lists only dishes that fit the craving's diet and allergens the menu data can show
(vegan, vegetarian, gluten-free; nuts, shellfish, dairy; matched word by word as in the Dietary agent, so "nut
allergies" counts), and the model picks one per place with `pick_dish` (if it skips a place that has one, the first
fitting dish is used, counted in `vegaseats.dishes.fallback_count`). Other limits, such as egg or halal, come back in
`unchecked` and are named in `text` as not checked. It answers `{dishes, text, unchecked, error}`; `text` shows each
dish as a markdown image, so the photo links are in the agent's output messages (span attributes
`gen_ai.output.messages`: the Menu runtime sets
`OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental,gen_ai_span_attributes_only` in `agentcore.json`). Photo
URLs are `<chat-url>images/...` in AWS, signed (CloudFront signed URLs, 7 to 8 days; the model writes the plain URLs; in
its reply the agent shows each photo as an inline thumbnail, a `data:` image, which the CloudWatch console's content
security policy allows, with a link to the signed full photo); locally they point at the stand-in, which serves `scripts/local/dish-images/` (`data/dish-images.zip`, photos and thumbnails, unzipped there by `run-local.sh`, so local traces show the thumbnails inline too); without photos there, at the deployed `<chat-url>images/` of the account your AWS credentials are for, signed with the Web stack's key, so you need no photos of your own
(also with the real services through a tunnel, which doesn't serve photos):

The agents are Starlette apps, so uvicorn serves them; the Recommender runs through `npm start`, which already loads
the ADOT Node auto-instrumentation. For the Python agents the scripts put ADOT's sitecustomize directory on `PYTHONPATH`
when a host tool hasn't already done it, which is what `opentelemetry-instrument` does, so a tracing tool on the host
(e.g. the Omni IDE extension, whose collector listens on `127.0.0.1`) reaches the agent process directly and the start
command needs no wrapper.

Locally each agent is named the way AgentCore names it in AWS (`vegaseats_<runtime>.DEFAULT`) and gets
`service.namespace=vegaseats,deployment.environment=local`, so a local trace matches the deployed one. Like AgentCore,
the script sets the name in `OTEL_RESOURCE_ATTRIBUTES` and unsets `OTEL_SERVICE_NAME`: an IDE's `.env.omni` gives
every process the same `OTEL_SERVICE_NAME`, which Strands TypeScript would also use as `gen_ai.system`. Agents listen
on `127.0.0.1` only.

### Onboard the Concierge in the Omni IDE extension

Set the start command to `scripts/run-local.sh`; the Concierge runs on the port set in Omni. All five agents then run with the
environment the extension gives the Concierge, AWS credentials included. The scripts source `.env.omni` (written by the
extension), so the agents send to its collector with the current token; without it the collector answers 401. The
token changes whenever the collector restarts, so start the agents again after restarting the IDE.

For the real services in your account instead of the stand-in, set it to
`scripts/run-cloud.sh --tunnel-profile <your profile>` (see "Local agents with the real services").

### Deploy the agents

The agents are part of `cdk deploy --all`. To deploy only them after a code change, from `infra/`:

```bash
npx cdk deploy VegasEats-dev-Agents --exclusively
```

(`scripts/deploy.sh agents` does the same.) To call a runtime, use the chat page or the AWS CLI. A structured
request carries the user and session IDs through to the services. Each runtime's ARN is in SSM:

```bash
aws bedrock-agentcore invoke-agent-runtime \
  --agent-runtime-arn "$(aws ssm get-parameter --name /vegaseats/dev/agents/finder-arn --query Parameter.Value --output text)" \
  --runtime-session-id demo-session-0000000000000000000000001 --content-type application/json --accept application/json \
  --cli-binary-format raw-in-base64-out \
  --payload '{"craving": {"cuisine": "thai", "near": "the Strip"}, "userId": "demo-user", "sessionId": "demo-session-0000000000000000000000001"}' \
  finder.json
```

The Concierge takes `{"prompt", "userId", "sessionId"}`. Reuse the session ID for follow-ups; the conversation
state is in AgentCore Memory under actor `userId` and session `sessionId`:

```bash
aws bedrock-agentcore invoke-agent-runtime \
  --agent-runtime-arn "$(aws ssm get-parameter --name /vegaseats/dev/agents/concierge-arn --query Parameter.Value --output text)" \
  --qualifier prod \
  --runtime-session-id demo-session-0000000000000000000000002 --content-type application/json --accept application/json \
  --cli-binary-format raw-in-base64-out \
  --payload '{"prompt": "something spicy near the Strip under $40", "userId": "demo-user", "sessionId": "demo-session-0000000000000000000000002"}' \
  concierge.json
aws bedrock-agentcore list-events --memory-id <conciergeMemory id> --actor-id demo-user \
  --session-id demo-session-0000000000000000000000002   # the LangGraph checkpoints
```

## Chat page

`VegasEats-<env>-Web` serves a static chat page, `POST /api/chat`, `POST /api/user` and the dish photos (`/images/*`) from one CloudFront
distribution. The URL is the stack output `ChatUrl` and the SSM parameter `/vegaseats/<env>/chat-url`.

chat-api (`infra/lambda/chat_api/index.js`) is a Node.js 22 Lambda with response streaming (`RESPONSE_STREAM` Function
URL; Python Lambdas can't stream). With `accept: text/event-stream` it answers with server-sent events as the Concierge
sends them: first `{"type": "turn", "traceId": ...}`, then the Concierge's events (`step`, `progress`, `delta`, `final`), or
`{"type": "error", ...}` if the turn fails after it started. Without that header it answers with one JSON body,
`{"events": [...], "traceId": ...}` (no `step` or `delta` events), as `scripts/smoke.sh` and the traffic generator expect; a
turn that fails after the Concierge started, or ends without a `final` event, is a 502 with an `error` for them. Errors
before the Concierge answers (bad input, throttling, not deployed) are JSON with a 4xx/5xx status either way. The
deploy runs `npm ci` from its `package-lock.json` (in the Lambda build image when npm isn't installed). Its own
`invoke concierge` span (INTERNAL) ends after the last event; the SDK's `InvokeAgentRuntime` span ends when the
headers arrive and draws the service-map edge.

```bash
cd infra && AWS_PROFILE=<your profile> AWS_REGION=<your Region> npx cdk deploy VegasEats-dev-Web --require-approval never
```

- **User ID:** a QR scan (`?src=qr`, which the page's Share code adds) always gets a new
  readable ID, `user-1`, `user-2` and so on, even in a browser that already has one: the page calls `POST /api/user`,
  which adds one to a counter item in the stack's `UserCounter` DynamoDB table (an atomic `UpdateItem ADD`, so two
  scans never get the same number). If that call fails the page uses `user-` plus 8 random hex characters. Without
  `?src=qr` the ID is, in order: a valid `?u=` in the URL, else the ID saved in the browser's `localStorage`, else a new
  random UUID. The page saves it and rewrites the address bar to `...?u=<id>` (no reload), so the URL is a link to that
  user and a reload keeps it. Each user ID has its own AgentCore Memory.
  Opening a link that has `?u=` continues that user's memory (you can reopen someone's link on another device);
  sharing such a link shares that memory. An invalid `?u=` (not `user-<number>` or 8-100 letters, digits or hyphens) is ignored.
  `/api/user` sits behind the same CloudFront behavior, WAF rate limit and Lambda as `/api/chat`; the chat Lambda
  can only `UpdateItem` that table. The header's **ⓘ IDs** button shows `You are <ID>` (a `user-` ID in full, otherwise
  the first 8 characters) with a Copy button for the full ID.
- **Session ID:** a new UUID plus a timestamp on every page load (AgentCore requires at least 33 characters).
  **ⓘ IDs** also shows `Session <first 8 characters>` with a Copy button for the full ID; **New chat** starts a new session.
  Reload the page to start a fresh conversation; keep it open for follow-ups.
- **Trace ID:** each answer shows a muted `trace <first 8 characters>` with a Copy button. chat-api returns the full
  32-hex ID as `traceId` in the response (omitted when OpenTelemetry is not active).
- **Finding a flow from an ID:** in CloudWatch Logs Insights on `aws/spans`, search by prefix with
  `filter attributes.session.id like /^<8 chars>/` (or `traceId like /^<8 chars>/` for a trace); the full IDs are in the
  runtime log groups.
- **Example prompts:** the Concierge's welcome comes with three tap-to-send examples, so nobody has to type on a phone
  to get started.
- **Answers:** while a turn runs, a card shows the five agents and the time so far. The page asks for
  `text/event-stream`, so each agent's row turns from waiting to running (with what it's doing) to done (with its
  time) as the Concierge's events arrive; with a JSON answer the rows just wait. The answer shows the Concierge's text,
  a card per pick (the dish photo, rank, cuisine, neighborhood, rating, average check, distance, open now, the Menu
  agent's dish to try with its price and why, and a warning for anything the Dietary agent couldn't check; the photo
  only from this site's `/images/`, lazy-loaded, and left out if it doesn't load, so a photo not uploaded yet shows no
  broken image), the Concierge's `suggestions` as tap-to-send chips, and a folded "How my team found these"
  with each agent's step and time. The Concierge's text shows as it's written (its `delta` events) in a bubble under the
  agents' card, and the `final` event's text replaces it at the end; a turn that fails leaves no half answer. With a
  JSON answer the text shows at the end. A Concierge without these fields still works (text, names and steps only).
- **Dish photos:** `<chat-url>images/dishes/<cuisine>/<dish>.jpg`, the `image` paths in `data/menus.json`, from a
  private S3 bucket of their own (SSM `/vegaseats/<env>/dish-photos-bucket`) that only this distribution can read.
  CloudFront serves them only with a **signed URL**: an unsigned or expired request gets its 403 before S3. The Menu
  agent signs each photo URL it returns (valid for 7 to 8 days, until a midnight UTC), so the chat page and trace
  views on any site can show the photos; its traces show a 240 px thumbnail of
  each photo inline (`images/thumbs/dishes/...`, as a `data:` image) with a link to the full photo. The signing key pair is made in the account by the Web stack
  (a custom resource, `infra/lambda/photo_signing_key`): the private key only ever lives in a Secrets Manager secret
  (ARN in SSM `/vegaseats/<env>/photo-signing-secret-arn`, version stage `r<rotation>`; the Menu runtime is the only
  runtime granted read), CloudFront has the public key (`/vegaseats/<env>/photo-signing-key` holds its ID and the
  stage, together). To replace the key pair, deploy the Web stack with `-c photoKeyRotation=2` (then 3, ...), and pass
  the same value on every later Web deploy (a lower value fails the deploy, so a forgotten flag can't bring back a
  replaced key): it revokes every photo URL signed with the old key, and photo links can
  answer 403 for a few minutes until the Menu agent picks up the new key. The repository carries the photos only as
  `data/dish-images.zip` (`dishes/<cuisine>/<dish>.jpg` plus their thumbnails in `thumbs/dishes/`). The photos are
  640 px wide at JPEG quality 72 (about 34 KB): sharp on a phone (a card is at most 232 px wide there) and with three
  picks on a 2x laptop screen, though a desktop answer with one or two picks stretches its cards wider than that. The
  thumbnails are 240 px at quality 65 (about 7 KB). Both are kept small for a crowded conference network. Make a new photo
  the same way, upright with no metadata, and its thumbnail from the full photo. Every Web deploy extracts the zip into the photo
  bucket under `images/` (a CDK `BucketDeployment`, `DeployDishPhotos`), deletes photos under `images/` that aren't in
  it, and clears CloudFront's cache of `/images/*`, so replaced photos show within a minute or two. Browsers keep a
  photo 5 minutes and CloudFront a day. `scripts/smoke.sh` checks that a photo and its thumbnail are refused unsigned
  and served with a URL it signs.
- **Notice:** under the input, "Demo app · please don't enter personal info".
- **Public:** the page and `/api/*` are open to anyone with the URL. The WAF rate-based rule (2000 `/api/` requests
  per source IP in 5 minutes, `-c chatRateLimit=<n>`) and chat-api's reserved concurrency of 50 cap the use.
- **Share:** the header's **Share** button shows a QR code of this page's address with `?src=qr` (never the viewer's user
  ID), so you can show it on a screen; each phone that scans it gets its own chat, counted as a QR
  scan. The code is drawn in the browser by `web/vendor/qrcode.js` (qrcode-generator 1.4.4, MIT, served from the site
  because of the CSP).
- **Entry source and QR code:** a valid `?src=` (1-20 lowercase letters, digits or hyphens) is saved in the browser the
  first time, removed from the address bar (a shared link doesn't count as a scan), and sent with every turn as `source`.
- **Trust:** the browser chooses its own `userId`, so anyone who knows an ID could reuse that user's memory. Fine for a demo, not for production.
- **Limit:** a prompt is at most 500 characters.
- **Guardrail:** the Concierge's chat model calls go through a Bedrock Guardrail, `vegaseats-<env>-concierge`, created
  with a fixed version by the Agents stack (`infra/lib/agents-stack.ts`), because the page is public and has no login.
  It filters hate, insults, sexual content, violence and misconduct (medium strength, prompt and answer), blocks prompt
  attacks (high strength, prompt only) and has two denied topics, "Not about food" (coding, homework, essay writing, math
  problems, science explanations, politics and current news) and "Programming" (writing or debugging code). Only the diner's newest message is checked on the way in, not the Concierge's own instructions,
  the earlier conversation or the search results: the Converse call sends it as a `guard_content` block, which the chat span's input messages show as
  its own part. When it blocks the diner's message, the page shows "Sorry, I can only help with finding a great place
  to eat in Las Vegas. What are you craving?" with no picks, and the Concierge's request span gets `vegaseats.guardrail.action=INTERVENED` (also when it blocks the reply after
  a search, which then falls back to the Recommender's pitch). The blocked
  call's Bedrock span has the finish reason `guardrail_intervened`. It adds a guardrail check before and
  after each call (about 0.3 s per Haiku call in a test, 2026-11); in the async mode below, the reply check runs while
  the reply streams. To turn it off, remove the
  `GUARDRAIL_ID` and `GUARDRAIL_VERSION` entries from the Concierge's environment in `infra/lib/agents-stack.ts` and
  deploy the Agents stack; without
  `GUARDRAIL_ID` the Concierge runs without a guardrail, as it does locally.
  The reply is checked as it streams (`streamProcessingMode: async`): the page shows the text as the model writes it,
  and if the guardrail blocks the reply, the stream stops and the page replaces what it showed with the turn's final
  text: the blocked message, or for the reply after a search the Recommender's pitch. So blocked reply text can show
  for a moment; the diner's message is still checked before the model runs.
  The default (sync) mode would hold each reply until it was checked, so a short reply wouldn't stream at all.
- **Prompt text in traces:** the agents record LLM inputs and outputs on their spans (ADOT's GenAI content capture is
  left on), so a trace shows what each model was told and answered, including what the diner typed. Check a trace
  before putting it on a shared screen. To turn it off, add `AWS_GENAI_CONTENT_EXTRACTION_OPT_OUT=true` to the Python
  runtimes' environment variables in `agentcore/agentcore.json`.
- **Concurrency:** chat-api reserves 50 Lambda executions (about 15 s per turn, so about 3 turns a second). Reserving them
  needs an account Lambda concurrency limit of at least 150; check it with `aws lambda get-account-settings` first. Beyond
  50 at once, requests get a 429 and the page asks the diner to try again.
- **WAF:** an AWS WAF web ACL on the distribution rate-limits `/api/*` to 2000 requests per IP per 5 minutes (answer: 429
  with the page's "Lots of people are asking right now" message) and blocks IPs on the AWS IP reputation list. Change the
  limit with `npx cdk deploy VegasEats-dev-Edge -c chatRateLimit=<n>`. Attendees on venue Wi-Fi often share one public IP,
  so the limit is per room, not per person; raise it for a big crowd. About $5/month per web ACL + $1/month per rule
  + $0.60 per million requests (2026-10 list prices; about $7/month with the two rules). CloudFront web ACLs can only be
  created in us-east-1, so the web ACL is in the `VegasEats-<env>-Edge` stack there, whatever the app's Region; CDK
  passes its ARN to the Web stack (a cross-Region reference through SSM when the Regions differ).
- **Errors:** `/api/chat` answers 400 for invalid JSON, an empty or too long prompt, or malformed IDs; 429 when the
  concierge is throttled; 502 when it is unavailable or returns something unreadable. The page shows the message.
- **POST bodies:** CloudFront signs requests to the Lambda function URL, which needs the body's SHA-256 in the
  `x-amz-content-sha256` header. The page adds it; with curl, add it yourself:

```bash
BODY='{"prompt":"best steak, dont care about price","userId":"test-user-0001","sessionId":"test-session-0000000000000000000000000001"}'
curl -s -X POST "<ChatUrl>api/chat" -H 'content-type: application/json' \
  -H "x-amz-content-sha256: $(printf '%s' "$BODY" | sha256sum | cut -d' ' -f1)" -d "$BODY"
```

### Smoke test

`scripts/smoke.sh <chat-url>` posts the four demo prompts, each in its own new session, and prints the status,
latency, pick names and session ID of each. It exits non-zero if any prompt does not return 200 with a `final` event and
at least one pick; add `--allow-empty` (before the URL) to accept a `final` event with no picks. Needs `curl` and `python3`.

```bash
scripts/smoke.sh https://<id>.cloudfront.net/
scripts/smoke.sh --check-traces [session-id...]   # prints the CloudWatch Logs Insights queries; runs nothing
```

### Traffic generator (optional)

`VegasEats-<env>-Traffic` keeps recent traces in the account: an EventBridge Scheduler schedule runs a Lambda every
5 minutes, and each run plays 1 short chat picked at random from `infra/lambda/traffic_gen/conversations.py`, written
the way people type on a phone (most are ordinary asks; a few are vague, name an allergy or a place we don't know, ask
about the picks or make small talk, or go off topic, so those paths show up too). The Lambda posts to the public chat endpoint like the
page does, so each turn is a full trace; turns use users `traffic-diner-01` to `25` (returning users have memory) and
carry `vegaseats.entry.source=traffic` on the chat-api span. It is not deployed unless you opt in:

```bash
cd infra && npx cdk deploy VegasEats-dev-Traffic --exclusively -c trafficGenerator=true
# optional: -c trafficEveryMinutes=<5-1440> (default 5) -c trafficConversations=<1-10> (default 1)
```

The Lambda logs one JSON line per turn (prompt, status, seconds, picks, trace ID) to its log group (kept 7 days). To pause
it, disable the schedule in the EventBridge Scheduler console; to remove it, destroy the stack (see [docs/cleanup.md](cleanup.md)). With the
defaults it is about 4 turns per run, about 180 turns a day, and it keeps Aurora awake.
