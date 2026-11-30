"""Menu agent (Strands): picks one dish to try at each of the diner's picks, with its photo."""

import json

from urllib.parse import urlsplit

from bedrock_agentcore.runtime import BedrockAgentCoreApp
from strands import Agent
from strands.hooks import MessageAddedEvent

try:
    from opentelemetry import trace
except ImportError:  # running without ADOT
    trace = None

import services
from context import detach_request_ids, set_request_ids
from dishes import budget_of, limits
from model.load import load_model
from prompt_loader import get_prompt
from tools import MAX_PLACES, RequestState

app = BedrockAgentCoreApp()
log = app.logger

# With no dish photos (a local run without them), the lines leave the photo out.
NO_PHOTOS = "\nThere are no dish photos here: leave the photo out of each line."


def markdown(dishes):
    """The dishes as the chat shows them: one line each, with the photo."""
    return "\n".join(f"**{d['restaurant']}**: " + (f"![{d['name']}]({d['image_url']}) " if d.get("image_url") else "")
                     + f"{d['name']} (${d['price_usd']}), {d['why']}"
                     for d in dishes)


# --- VegasEats business attributes ---
def set_business_attributes(dishes, fallbacks, links_signed, thumbnails, unchecked):
    try:
        if trace is not None:
            span = trace.get_current_span()
            span.set_attribute("vegaseats.dishes.count", len(dishes))
            span.set_attribute("vegaseats.dishes.fallback_count", fallbacks)  # picked by code, not the model
            span.set_attribute("vegaseats.dishes.links_signed", links_signed)  # reply photos given a signed URL
            span.set_attribute("vegaseats.dishes.thumbnails", thumbnails)  # reply photos shown as an inline thumbnail
            if unchecked:
                span.set_attribute("vegaseats.dishes.unchecked", unchecked)  # limits the menu data can't show
            if any(d["image_url"] for d in dishes):  # none without photos (a local run)
                # Paths, not URLs: a URL is signed, and a trace reader shouldn't get the photo with it.
                span.set_attribute("vegaseats.dishes.image_paths",
                                   [urlsplit(d["image_url"]).path if d["image_url"] else "" for d in dishes])
    except Exception:  # telemetry must never fail the turn
        log.exception("could not set business span attributes")
# --- end VegasEats business attributes ---


@app.entrypoint
def invoke(payload, context):
    payload = payload or {}
    token = set_request_ids(payload.get("userId"), payload.get("sessionId") or getattr(context, "session_id", None))
    try:
        places = [{"place_id": str(p["place_id"]), "name": p.get("name")}
                  for p in (payload.get("places") or []) if isinstance(p, dict) and p.get("place_id")][:MAX_PLACES]
        if not places:
            return {"dishes": [], "text": "", "unchecked": [], "error": "no places to pick dishes for"}
        craving = payload.get("craving") if isinstance(payload.get("craving"), dict) else {}
        checked, unchecked = limits(craving)
        try:
            images_base_url = services.images_base_url()
        except Exception:  # e.g. the Web stack (chat URL) isn't deployed: no photos to show
            log.exception("photo base URL lookup failed")
            return {"dishes": [], "text": "", "unchecked": unchecked, "error": "photo address unavailable"}
        system_prompt = get_prompt("menu_system")  # managed in prompts.json (Omni prompt management)
        if not system_prompt:
            log.error("prompts.json has no menu_system prompt")
            return {"dishes": [], "text": "", "unchecked": unchecked, "error": "menu prompt missing"}
        state = RequestState(places, checked, unchecked, images_base_url, budget_of(craving))
        task = json.dumps({"craving": craving, "unchecked": unchecked, "restaurants": places})
        agent = Agent(name="Menu", model=load_model(), system_prompt=system_prompt + ("" if images_base_url else NO_PHOTOS),
                      tools=state.tools())
        agent.hooks.add_callback(MessageAddedEvent, state.fix_photo_links)
        try:
            agent(task)
        except Exception:  # e.g. a Bedrock throttle: the menus already fetched still give fallback picks
            log.exception("menu agent run failed")
            state.error = state.error or "menu agent run failed"
        try:
            state.fill_in()
            dishes = state.dishes()
        finally:
            state.close()
        set_business_attributes(dishes, state.fallbacks, state.links_signed, state.thumbnails,
                                unchecked)
        log.info("menu dishes=%d of places=%d fallbacks=%d unchecked=%s error=%s", len(dishes), len(places),
                 state.fallbacks, unchecked, state.error)
        text = markdown(dishes)
        if dishes and unchecked:
            text += f"\nCouldn't check against the menus: {', '.join(unchecked)}. Ask the restaurant."
        return {"dishes": dishes, "text": text, "unchecked": unchecked, "error": state.error}
    finally:
        detach_request_ids(token)


if __name__ == "__main__":
    app.run()
