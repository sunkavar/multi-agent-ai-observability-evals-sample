# Menu agent

A Strands (Python) agent on AgentCore. For each of the diner's picks (at most three) it calls `get_menu`
(restaurant-svc `GET /restaurants/{place_id}/menu`), then `pick_dish` with the one dish that fits the craving: diet and
allergens are hard limits, then spice, taste and price. It answers `{dishes, text, unchecked, error}`: each dish has
its `image_url`, and `text` lists them as markdown images, `**<restaurant>**: ![<dish>](<image_url>) ...`, so the photo
links are in the agent's output messages in the trace: as span attributes (`gen_ai.input.messages`,
`gen_ai.output.messages`, like other frameworks' GenAI spans), because its runtime sets
`OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental,gen_ai_span_attributes_only` (Strands otherwise records
messages as span events, which many trace views don't show). Diet and allergen values are matched word by word as in the
Dietary agent ("nut allergies", "dairy free"); values the menu data can't show (egg, halal) come back in `unchecked`
and `text` says they weren't checked.

Photo URLs: `<chat-url>images/<image>` in AWS (the chat URL from SSM `/vegaseats/<env>/chat-url`), as CloudFront
signed URLs valid for 7 to 8 days (until a midnight UTC, so a photo keeps one URL all day): CloudFront serves the
photos only with a signature. The agent reads the key pair ID
and the secret's version stage (`/vegaseats/<env>/photo-signing-key`, one value) and that private key (the Web
stack's secret; this is the only runtime granted read), re-reads them every 5 minutes, and after a failed read keeps
the key it read before and tries again a minute later. The model sees only the plain URLs (copying signatures made its
reply slow and not always exact). In its final reply (the agent span's output) each photo becomes its 240 px
thumbnail inline, as a `data:` image fetched from `<chat-url>images/thumbs/<image>` (`vegaseats.dishes.thumbnails`),
followed by a `[full photo]` link to the signed URL: the CloudWatch console's content security policy blocks images
from other sites, but not `data:` images or links. A photo without a thumbnail gets its signed URL as the image
(`vegaseats.dishes.links_signed`). Each dish also carries its thumbnail (`thumbnail`), which the Concierge inlines on
its cards. A thumbnail starts downloading as soon as its dish is picked (`pick_dish`), so it's usually ready by the
time the reply is written; the reply and the dishes wait at most 2 s in all for one still downloading
(`THUMBS_WAIT_S`), and a late one is shown as its photo's URL instead. A dish picked by code (a restaurant the model
skipped) only starts its download at the end, so it gets 2 s of its own. A download gets two attempts of up to 3 s
each, 6 s in all: the second after a connection error, a timeout or a 5xx. The model's own chat span keeps the plain links; `text` has the signed URLs. Locally, `scripts/run-local.sh` starts it on `127.0.0.1:18085` with the
photos from `scripts/local/dish-images/` (unzipped from `data/dish-images.zip`) when the local stand-in serves them (unsigned), or else the deployed ones
(signed), as with the real services through a tunnel.

Request: `{"places": [{"place_id": ..., "name": ...}], "craving": {...}, "userId": ..., "sessionId": ...}`.
