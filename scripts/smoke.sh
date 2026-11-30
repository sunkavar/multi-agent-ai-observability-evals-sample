#!/usr/bin/env bash
# Smoke test for the chat API: POST the four demo prompts, each in its own new session.
#
# Usage:
#   scripts/smoke.sh [--allow-empty] [--no-photos] <chat-url>   e.g. scripts/smoke.sh https://<id>.cloudfront.net/
#   scripts/smoke.sh --check-traces [session-id...]   only PRINTS the Logs Insights queries; runs nothing
#
# A prompt passes with HTTP 200 and a "final" event with picks, or with suggestions (nothing open or fitting right
# now); --allow-empty accepts any final event. Then a dish photo and its thumbnail must be refused unsigned and served
# signed with the Web stack's key, which needs AWS credentials; --no-photos skips that.
# VEGASEATS_ENV picks the environment (default dev), VEGASEATS_REGION the region (default us-east-1).
set -euo pipefail
export LC_ALL=C   # dot decimals in printf, whatever the user's locale

PROMPTS=(
  "spicy Thai near the Bellagio under \$40"
  "vegan dinner near the Strip"
  "open late near Fremont Street, nut allergy"
  "best ramen near the Venetian"
)

check_traces() {
  local filter='attributes.session.id like /./'
  if [ "$#" -gt 0 ]; then
    local ids; ids=$(printf '"%s", ' "$@"); filter="attributes.session.id in [${ids%, }]"
  fi
  cat <<QUERIES
These queries are only printed; run them yourself (CloudWatch console > Logs Insights, or aws logs start-query).
Region ${VEGASEATS_REGION:-us-east-1}. Use a time range that covers the smoke run, and allow a minute or two for span delivery.

1) Spans by session, from the aws/spans log group. One trace ID per session means one trace per session turn:

   Log group: aws/spans

   fields @timestamp, traceId, name, attributes.session.id as session
   | filter ${filter}
   | stats count(*) as spans, count_distinct(traceId) as traces, min(@timestamp) as first by session
   | sort first desc

2) Business attributes on the agent spans, from the runtime log groups:

   Log groups: /aws/bedrock-agentcore/runtimes/vegaseats_*-DEFAULT, and vegaseats_concierge-*-prod for the Concierge
   Log stream: spans

   fields @timestamp, @log, name, traceId,
          attributes.vegaseats.craving.cuisine as cuisine,
          attributes.vegaseats.craving.max_price_usd as max_price,
          attributes.vegaseats.craving.diet as diet,
          attributes.vegaseats.candidates.count as candidates,
          attributes.vegaseats.kept.count as kept,
          attributes.vegaseats.rejected.count as rejected,
          attributes.vegaseats.picks.count as picks,
          attributes.vegaseats.dishes.count as dishes
   | filter @logStream = "spans"
   | filter ${filter}
   | filter ispresent(cuisine) or ispresent(candidates) or ispresent(kept) or ispresent(picks) or ispresent(dishes)
   | sort @timestamp desc
   | limit 100
QUERIES
}

# GET a URL into STATUS, TYPE and $PHOTO_BODY. The URL goes on stdin so a signed URL never shows in the process list.
probe() {
  local result
  result=$(printf 'url = "%s"\n' "$1" | curl -sS -K - -o "$PHOTO_BODY" -w '%{http_code} %{content_type}' \
    --connect-timeout 10 --max-time 30 2>/dev/null) || true
  STATUS=000 TYPE=
  read -r STATUS TYPE <<<"${result:-000}" || true
}
# CloudFront's own refusal of an unsigned request (403, MissingKey), not S3's (a 403 for a missing object, say).
refused_unsigned() { [ "$STATUS" = 403 ] && grep -q MissingKey "$PHOTO_BODY"; }
check_photos() {
  local base=$1 env=${VEGASEATS_ENV:-dev} region=${VEGASEATS_REGION:-us-east-1} key_id key_stage secret sample path
  local signing expires signed root
  root=$(cd "$(dirname "$0")/.." && pwd)
  PHOTO_BODY=$(mktemp) KEY_FILE=$(mktemp)   # mode 600; both deleted at exit
  trap 'rm -f "$PHOTO_BODY" "$KEY_FILE"' EXIT
  signing=$(aws ssm get-parameter --region "$region" --name "/vegaseats/$env/photo-signing-key" \
    --query Parameter.Value --output text) || { echo "smoke: can't read /vegaseats/$env/photo-signing-key" >&2; return 1; }
  read -r key_id key_stage _ <<<"$signing" || true
  [[ -n "$key_id" && "$key_stage" =~ ^r[1-9][0-9]*$ ]] || { echo "smoke: unexpected photo-signing-key value" >&2; return 1; }
  secret=$(aws ssm get-parameter --region "$region" --name "/vegaseats/$env/photo-signing-secret-arn" \
    --query Parameter.Value --output text) || { echo "smoke: can't read /vegaseats/$env/photo-signing-secret-arn" >&2; return 1; }
  aws secretsmanager get-secret-value --region "$region" --secret-id "$secret" --version-stage "$key_stage" \
    --query SecretString --output text >"$KEY_FILE" || { echo "smoke: can't read the photo signing key" >&2; return 1; }
  sample=$(python3 -c 'import json,sys; print(min(d["image"] for m in json.load(open(sys.argv[1])).values() for d in m))' \
    "$root/data/menus.json")
  expires=$(date -u -d '+5 minutes' +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -v+5M +%Y-%m-%dT%H:%M:%SZ)
  for path in "$sample" "thumbs/$sample"; do
    probe "${base}images/$path"
    refused_unsigned || { echo "FAIL  unsigned ${base}images/$path answered $STATUS ($TYPE), not CloudFront's 403 (MissingKey)" >&2; return 1; }
    signed=$(aws cloudfront sign --url "${base}images/$path" --key-pair-id "$key_id" --private-key "file://$KEY_FILE" \
      --date-less-than "$expires") || { echo "smoke: aws cloudfront sign failed" >&2; return 1; }
    probe "$signed"
    case "$STATUS $TYPE" in
      "200 image/jpeg"*) echo "ok    photo images/$path: refused unsigned, served signed" ;;
      *) echo "FAIL  signed ${base}images/$path answered $STATUS ($TYPE), not 200 image/jpeg" >&2; return 1 ;;
    esac
  done
}

if [ "${1:-}" = "--check-traces" ]; then shift; check_traces "$@"; exit 0; fi
ALLOW_EMPTY=0 PHOTOS=1 ARGS=()
for arg in "$@"; do
  case "$arg" in
    --allow-empty) ALLOW_EMPTY=1 ;;
    --no-photos) PHOTOS=0 ;;
    *) ARGS+=("$arg") ;;
  esac
done
if [ "${#ARGS[@]}" -ne 1 ]; then
  echo "Usage: scripts/smoke.sh [--allow-empty] [--no-photos] <chat-url> | --check-traces [session-id...]" >&2; exit 2
fi
set -- "${ARGS[@]}"

URL="${1%/}/api/chat"
USER_ID="smoke-user-$(python3 -c 'import uuid; print(uuid.uuid4().hex[:12])')"
FAILED=0

for PROMPT in "${PROMPTS[@]}"; do
  SESSION_ID="smoke-$(python3 -c 'import uuid; print(uuid.uuid4())')"   # 42 characters: letters, digits, hyphens
  BODY=$(python3 -c 'import json,sys; print(json.dumps({"prompt": sys.argv[1], "userId": sys.argv[2], "sessionId": sys.argv[3]}))' \
    "$PROMPT" "$USER_ID" "$SESSION_ID")
  SHA=$(printf '%s' "$BODY" | python3 -c 'import hashlib,sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())')
  OUT=$(mktemp)
  # curl exits non-zero on connection failures; keep going so every prompt is reported.
  STATS=$(curl -s -o "$OUT" -m 70 -w '%{http_code} %{time_total}' -X POST "$URL" \
    -H 'content-type: application/json' -H "x-amz-content-sha256: $SHA" -d "$BODY") || STATS="000 0"
  STATUS=${STATS%% *}; SECONDS_TAKEN=${STATS##* }
  VERDICT=$(python3 - "$OUT" "$STATUS" "$ALLOW_EMPTY" <<'PY'
import json, sys
path, status, allow_empty = sys.argv[1], sys.argv[2], sys.argv[3] == "1"
try:
    events = json.load(open(path)).get("events", [])
except Exception:
    events = []
final = [e for e in events if isinstance(e, dict) and e.get("type") == "final"]
names = [p.get("name", "?") for p in (final[0].get("picks") or [])] if final else []
# No picks with suggestions: nothing open or fitting right now (an honest answer); without: a failure.
none_now = bool(final) and not names and bool(final[0].get("suggestions"))
ok = status == "200" and bool(final) and (bool(names) or none_now or allow_empty)
if names:
    detail = ", ".join(names)
elif final:
    answer = " ".join(str(final[0].get("answer") or "").split())
    detail = ("(no picks: nothing open or fitting now) " if none_now else "(no picks) ") + (answer[:90] + "..." if len(answer) > 90 else answer)
else:
    detail = "(no final event)"
print(("ok" if ok else "FAIL") + "|" + detail)
PY
)
  rm -f "$OUT"
  printf '%-4s  %s  %6.1fs  "%s"\n      picks: %s\n      session: %s\n' \
    "${VERDICT%%|*}" "$STATUS" "$SECONDS_TAKEN" "$PROMPT" "${VERDICT#*|}" "$SESSION_ID"
  [ "${VERDICT%%|*}" = "ok" ] || FAILED=1
done

if [ "$PHOTOS" -eq 1 ]; then check_photos "${1%/}/" || FAILED=1; fi
if [ "$FAILED" -ne 0 ]; then echo "smoke: at least one check failed" >&2; exit 1; fi
if [ "$ALLOW_EMPTY" -eq 1 ]; then echo "smoke: all prompts returned 200 with a final event"
else echo "smoke: all prompts returned 200 with picks, or an honest nothing-open-now answer"; fi
if [ "$PHOTOS" -eq 1 ]; then echo "smoke: the dish photos are refused unsigned and served signed"; fi
