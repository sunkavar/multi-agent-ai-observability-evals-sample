import os

from crewai import LLM

from prompt_loader import get_model_config

DEFAULT_MODEL_ID = "global.anthropic.claude-haiku-5-5"


def load_model() -> LLM:
    """Get the Bedrock model for CrewAI using IAM credentials. The model comes from prompts.json, else MODEL_ID."""
    managed = get_model_config("dietary_agent")
    model_id = managed["modelId"] if managed else os.environ.get("MODEL_ID", DEFAULT_MODEL_ID)
    # Haiku 5.5 thinks by default; this short step doesn't need it.
    llm = LLM(model=f"bedrock/{model_id}", stream=True,
              additional_model_request_fields={"thinking": {"type": "disabled"}},
              **(managed.get("parameters") or {} if managed else {}))
    llm.supports_tools = False
    return llm
