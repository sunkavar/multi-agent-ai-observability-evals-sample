"""Prompts from prompts.json (Omni prompt management), and the live version on every LLM span.

The file is the repository's own prompts.json; infra/lib/agents-stack.ts stages a copy beside this file for the
container, so a deployed agent reads the same prompts. A missing file or entry gives "" (None for a model): the
agents then fail with a clear error, since their prompts live only here.

Identical in app/concierge, app/dietary, app/finder and app/menu; keep the copies in sync.
"""

import json
import os
from contextvars import ContextVar
from pathlib import Path

try:
    from opentelemetry import trace
    from opentelemetry.sdk.trace import SpanProcessor
except ImportError:  # running without ADOT
    trace = SpanProcessor = None

_cache = None
_cache_key = None
_active: ContextVar[tuple[str, str] | None] = ContextVar("omni_active_prompt", default=None)


def _path() -> Path | None:
    """OMNI_PROMPTS_OVERRIDE, else the repository's prompts.json, else the nearest one up (the container's own copy).

    The repository's file wins over the copy agents-stack.ts stages beside this one, so editing the repository's file
    (what Omni Studio does) always takes effect locally, however recently a synth staged its copy.
    """
    override = os.environ.get("OMNI_PROMPTS_OVERRIDE")
    if override:
        return Path(override)
    here = Path(__file__).resolve().parent
    directories = (here, *here.parents)
    root = next((d for d in directories if (d / ".git").exists()), None)
    if root and (root / "prompts.json").is_file():
        return root / "prompts.json"
    return next((d / "prompts.json" for d in directories if (d / "prompts.json").is_file()), None)


def _load() -> dict:
    """The prompts, re-read when the file changes. A half-written file (saved while editing) keeps the last good one."""
    global _cache, _cache_key
    path = _path()
    try:
        key = (str(path), path.stat().st_mtime) if path else None
        if key != _cache_key:
            _cache, _cache_key = (json.loads(path.read_text()) if path else {}), key
    except Exception:
        if _cache is None:
            _cache = {}
    return _cache if _cache is not None else {}  # no file found at all: nothing is managed


def get_prompt(name: str) -> str:
    """The prompt's system message, and the version for the LLM spans of this request. "" when it isn't managed."""
    data = _load().get(name, {})
    messages = data.get("messages", [])
    history = data.get("history", [])
    template = "\n".join(f"[{m['role']}]: {m['content']}" for m in messages)
    if history:
        version = history[-1].get("versionId", f"{name}-v{len(history)}")
        latest = history[-1].get("messages")
        if latest is not None:
            compare = data.get("_templateMessages", messages)
            normalize = lambda msgs: [(m.get("role"), m.get("content")) for m in msgs]  # noqa: E731
            if normalize(compare) != normalize(latest):
                version += "-draft"
    else:
        version = f"{name}-v1"
    _active.set((template, version))
    return next((m["content"] for m in messages if m["role"] == "system"), "")


def get_message(name: str, role: str) -> str:
    """One message of a prompt by role, without touching the active version. "" when it isn't managed."""
    messages = _load().get(name, {}).get("messages", [])
    return next((m["content"] for m in messages if m["role"] == role), "")


def get_model_config(name: str) -> dict | None:
    """{"providerId", "modelId", "parameters"} for the prompt, or None when it isn't managed."""
    return _load().get(name, {}).get("model")


if SpanProcessor is not None:
    class OmniPromptProcessor(SpanProcessor):
        """Puts the prompt template and its version on the spans of the request that loaded it."""

        def on_start(self, span, parent_context=None):
            active = _active.get()
            if active and span.is_recording():
                # Disable copying omni managed system pormpt in the spans, version alone is enough
                #span.set_attribute("llm.prompt_template.template", active[0])
                span.set_attribute("llm.prompt_template.version", active[1])

        def on_end(self, span):
            pass

        def shutdown(self):
            pass

        def force_flush(self, timeout_millis=None):
            return True

    # ADOT sets the SDK's tracer provider before the app imports this; without it there is nothing to add to.
    if hasattr(trace.get_tracer_provider(), "add_span_processor"):
        trace.get_tracer_provider().add_span_processor(OmniPromptProcessor())
