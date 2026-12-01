# How the VegasEats agents are instrumented

Five agents on four frameworks, traced with the AWS Distro for OpenTelemetry (ADOT).

## Part 1: Out of the box

### Switch ADOT on: one command, no tracing code

Python agents · [`app/menu/Dockerfile:37`](app/menu/Dockerfile#L37-L37)

```dockerfile
CMD ["sh", "-c", "export OTEL_RESOURCE_ATTRIBUTES=\"${OTEL_RESOURCE_ATTRIBUTES}${OTEL_RESOURCE_ATTRIBUTES:+${VEGASEATS_RESOURCE_ATTRIBUTES:+,}}${VEGASEATS_RESOURCE_ATTRIBUTES}\" && exec opentelemetry-instrument python -m main"]
```

TypeScript agent · [`app/recommender/Dockerfile:35`](app/recommender/Dockerfile#L35-L36)

```dockerfile
CMD ["sh", "-c", "export OTEL_RESOURCE_ATTRIBUTES=\"${OTEL_RESOURCE_ATTRIBUTES}${OTEL_RESOURCE_ATTRIBUTES:+${VEGASEATS_RESOURCE_ATTRIBUTES:+,}}${VEGASEATS_RESOURCE_ATTRIBUTES}\" && exec node --import @aws/aws-distro-opentelemetry-node-autoinstrumentation/register \
     --experimental-loader=@opentelemetry/instrumentation/hook.mjs dist/main.js"]
```

That's all it takes for every agent to emit GenAI spans:

| Agent | Framework | Spans made by | Agent spans |
|---|---|---|---|
| Concierge | LangGraph | ADOT | `invoke_agent`, `chat` |
| Finder, Menu | Strands (Python) | Strands | `invoke_agent`, `chat`, `execute_tool` |
| Recommender | Strands (TypeScript) | Strands | `invoke_agent`, `chat`, `execute_tool` |
| Dietary | CrewAI | ADOT | `invoke_workflow`, `invoke_agent`, `chat`, `execute_tool` |

Every Bedrock call also gets a `chat` span with the model and token counts (ADOT's AWS SDK instrumentation), and calls between agents are joined into one trace.

### Configure it: environment variables

Set on each AgentCore runtime (`agentcore/agentcore.json`; the baggage keys in `infra/lib/agents-stack.ts`):

| Variable | Value | Does |
|---|---|---|
| `AGENT_OBSERVABILITY_ENABLED` | `true` | Export every span to AgentCore observability |
| `OTEL_PYTHON_DISTRO, OTEL_PYTHON_CONFIGURATOR` | `aws_distro, aws_configurator` | Use ADOT's setup (Python) |
| `OTEL_SEMCONV_STABILITY_OPT_IN` | `gen_ai_latest_experimental, gen_ai_span_attributes_only` | Latest GenAI attributes, on the spans (Strands) |
| `AWS_GENAI_CONTENT_EXTRACTION_OPT_OUT` | `true` | Keep prompts and replies on the spans |
| `OTEL_BAGGAGE_SPAN_ATTRIBUTE_KEYS` | `user.id,session.id` | Copy these baggage entries onto every span |

---

## Part 2: What we added

### 1. One session ID across all five agents

Omni and AgentCore Evaluations group a conversation's traces by `session.id`. Each agent puts the diner's session ID on its request span and in baggage, so it reaches every span and every sub-agent.

[`app/concierge/context.py:22`](app/concierge/context.py#L22-L35)

```python
def set_request_ids(user_id, session_id):
    """Record the IDs for this request. Returns a token for detach_request_ids (None without OpenTelemetry)."""
    _ids.set({"user_id": user_id or "", "session_id": session_id or ""})
    if trace is None:
        return None
    span = trace.get_current_span()
    ctx = context.get_current()
    if user_id:
        span.set_attribute("user.id", user_id)
        ctx = baggage.set_baggage("user.id", user_id, ctx)
    if session_id:
        span.set_attribute("session.id", session_id)
        ctx = baggage.set_baggage("session.id", session_id, ctx)
    return context.attach(ctx)
```

| Span | Attribute | Value |
|---|---|---|
| menu · `execute_tool pick_dish` | `session.id` | `korean-08c2eee3-5865-4447-85db-add57ffc9ef4` |

**Why it's code:** The AgentCore SDK doesn't set it. AgentCore puts the runtime session ID only on its own server span, so each agent copies the diner's ID onto the spans it creates.

### 2. Business attributes

What only the app knows: what the diner asked for, what the agents decided, and which managed prompt version answered. Filter and chart traces by outcome, not just latency and errors.

Concierge: the craving and the turn's outcome, on the request span · [`app/concierge/main.py:119`](app/concierge/main.py#L119-L131)

```python
        values = {
            "vegaseats.craving.cuisine": craving.get("cuisine"),
            "vegaseats.craving.max_price_usd": craving.get("max_price_usd"),
            "vegaseats.craving.diet": ",".join(craving.get("diet") or []) or None,
            "vegaseats.guardrail.action": guardrail_action,  # "INTERVENED" when the Bedrock Guardrail blocked the turn
            # On a turn that searched: the tool call ID and how many picks were returned.
            "vegaseats.search.call_id": search_call_id,
            "vegaseats.search.picks": picks_count,
            # On a turn that searched: whether it repeated an earlier search of the session and got other picks (an
            # inconsistent answer), and how many earlier searches of the session had the same criteria.
            "vegaseats.search.inconsistent": None if repeat is None else bool(repeat),
            "vegaseats.search.repeat_count": repeat["count"] if repeat else None,
        }
```

Every span: the managed prompt's version · [`app/concierge/prompt_loader.py:89`](app/concierge/prompt_loader.py#L89-L97)

```python
    class OmniPromptProcessor(SpanProcessor):
        """Puts the prompt template and its version on the spans of the request that loaded it."""

        def on_start(self, span, parent_context=None):
            active = _active.get()
            if active and span.is_recording():
                # Disable copying omni managed system pormpt in the spans, version alone is enough
                #span.set_attribute("llm.prompt_template.template", active[0])
                span.set_attribute("llm.prompt_template.version", active[1])
```

| Span | Attribute | Value |
|---|---|---|
| concierge · `chat global.anthropic.claude-haiku-5-5` | `llm.prompt_template.version` | `concierge_system-v2` |
| menu · `POST /invocations` | `vegaseats.dishes.fallback_count` | `0` |
| concierge · `POST /invocations` | `vegaseats.craving.cuisine` | `korean` |
| concierge · `POST /invocations` | `vegaseats.craving.max_price_usd` | `25` |
| concierge · `POST /invocations` | `vegaseats.search.picks` | `2` |
| menu · `POST /invocations` | `vegaseats.dishes.image_paths` | `["/images/dishes/korean/galbi.jpg", "/images/dishes/thai/green-papaya-salad.jpg"]` |

`vegaseats.dishes.image_paths` lists the dishes the diner was shown. The model's `pick_dish` call names the dish it chose, so a difference between the two means the Menu agent promoted another dish.
