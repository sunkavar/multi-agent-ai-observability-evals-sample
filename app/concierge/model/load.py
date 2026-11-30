import os

from botocore.config import Config
from langchain_aws import ChatBedrockConverse
from langchain_core.messages import HumanMessage

from prompt_loader import get_model_config

DEFAULT_MODEL_ID = "global.anthropic.claude-haiku-5-5"

# Unset locally, so no guardrail.
GUARDRAIL_ID = os.environ.get("GUARDRAIL_ID")
GUARDRAIL_VERSION = os.environ.get("GUARDRAIL_VERSION")
# Same as the guardrail's blocked messaging (infra/lib/agents-stack.ts), for a reply with no text.
GUARDRAIL_BLOCKED = "Sorry, I can only help with finding a great place to eat in Las Vegas. What are you craving?"


def guardrail_enabled() -> bool:
    return bool(GUARDRAIL_ID and GUARDRAIL_VERSION)


def guarded_message(instructions: str, diner_text: str) -> HumanMessage:
    """Our instructions plus the diner's text, which goes in a guard_content block when the guardrail is on."""
    if not guardrail_enabled():
        return HumanMessage(content=instructions + diner_text)
    blocks = [{"type": "text", "text": instructions}] if instructions else []  # Bedrock rejects an empty text block
    return HumanMessage(content=blocks + [{"type": "guard_content", "text": diner_text}])


def load_model(read_timeout: float = 15, attempts: int = 2) -> ChatBedrockConverse:
    """The Bedrock chat model (prompts.json, else MODEL_ID), through the guardrail when GUARDRAIL_ID is set."""
    # The chat model runs inside the turn budget, so cap it: botocore's default is a 60 s read timeout.
    config = Config(read_timeout=read_timeout, connect_timeout=min(5, read_timeout),
                    retries={"total_max_attempts": attempts})
    managed = get_model_config("concierge_system")
    model_id = managed["modelId"] if managed else os.environ.get("MODEL_ID", DEFAULT_MODEL_ID)
    kwargs = dict(managed.get("parameters") or {}) if managed else {}
    if guardrail_enabled():
        # Async so the reply streams while it's checked; on intervention the page replaces it with the final text.
        kwargs["guardrails"] = {"guardrailIdentifier": GUARDRAIL_ID, "guardrailVersion": GUARDRAIL_VERSION,
                                "trace": "enabled", "streamProcessingMode": "async"}
    # Thinking off: Haiku 5.5 thinks by default and its thinking blocks would have to be replayed unchanged in the
    # history. disable_streaming=False: langchain-aws doesn't yet list Haiku 5.5 as streaming-capable.
    return ChatBedrockConverse(model=model_id,
                               config=config, streaming=True, disable_streaming=False,
                               additional_model_request_fields={"thinking": {"type": "disabled"}}, **kwargs)


def guardrail_intervened(raw) -> bool:
    """True if the guardrail blocked the call: Converse then stops with guardrail_intervened."""
    return (getattr(raw, "response_metadata", None) or {}).get("stopReason") == "guardrail_intervened"
