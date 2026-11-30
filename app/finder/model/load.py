import os

from strands.models.bedrock import BedrockModel

from prompt_loader import get_model_config

DEFAULT_MODEL_ID = "global.anthropic.claude-haiku-5-5"


def load_model() -> BedrockModel:
    """Get Bedrock model client using IAM credentials. The model comes from prompts.json, else the runtime's MODEL_ID."""
    managed = get_model_config("finder_system")
    model_id = managed["modelId"] if managed else os.environ.get("MODEL_ID", DEFAULT_MODEL_ID)
    # Haiku 5.5 thinks by default; these short tool-calling steps don't need it.
    return BedrockModel(model_id=model_id, additional_request_fields={"thinking": {"type": "disabled"}},
                        **(managed.get("parameters") or {} if managed else {}))
