#!/usr/bin/env bash
# Run one agent locally as a plain web server, without a container.
#
# Usage: scripts/local/agent.sh <agent>   run by scripts/local/run.sh, which checks the ports first; on its port from
#   scripts/local/ports.sh (VEGASEATS_PORT). To run the agents, use scripts/run-local.sh.
#
# It runs the runtime's entrypoint directly on the host, with no container runtime, so a tracing tool on the host
# (e.g. the Omni IDE extension) can pass OTEL settings straight to the process. The agents are Starlette apps, so
# uvicorn serves them and -p sets the port without touching `app.run()`.
#
# Differences from AWS: AgentCore Memory is not attached (the Concierge keeps state in memory), and the runtime's
# envVars come from agentcore.json below rather than from the deployed runtime.
# Needs uv (Python runtimes), Node 22 (recommender) and the services on SERVICES_URL, which scripts/local/run.sh
# starts (the in-memory stand-in, scripts/local/services.py, or the tunnel).
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
cd "$ROOT"

MANIFEST=agentcore/agentcore.json
RUNTIMES=$(python3 -c 'import json; print(" ".join(r["name"] for r in json.load(open("'"$MANIFEST"'"))["runtimes"]))')

usage() {
  echo "Usage: scripts/local/agent.sh <agent>   (agent: $RUNTIMES)" >&2
  exit 2
}

[ "$#" -eq 1 ] || usage
RUNTIME=$1
case " $RUNTIMES " in *" $RUNTIME "*) ;; *) echo "Unknown agent: $RUNTIME" >&2; usage ;; esac
# shellcheck source=scripts/local/ports.sh
. scripts/local/ports.sh
PORT=$(port_of "$RUNTIME")

# Plain assignments, so `set -e` catches a failing extraction: inside a heredoc it would be ignored
# and `read` would still succeed, leaving the values empty and the run pointed at the wrong directory.
RUNTIME_INFO=$(python3 -c '
import json, sys
name = sys.argv[1]
runtime = next(r for r in json.load(open(sys.argv[2]))["runtimes"] if r["name"] == name)
print(runtime["codeLocation"].rstrip("/"), runtime["entrypoint"], runtime["runtimeVersion"])
' "$RUNTIME" "$MANIFEST")
read -r CODE_LOCATION ENTRYPOINT RUNTIME_VERSION <<<"$RUNTIME_INFO"
[ -n "$CODE_LOCATION" ] && [ -n "$ENTRYPOINT" ] && [ -n "$RUNTIME_VERSION" ] || {
  echo "Could not read codeLocation, entrypoint and runtimeVersion for $RUNTIME from $MANIFEST" >&2
  exit 1
}

# The runtime's own envVars (MODEL_ID, OTEL_*) so the local run matches the deployed one. Anything
# already set in the environment wins, so a caller (or a host tracing tool) can override.
RUNTIME_ENV=$(python3 -c '
import json, sys
name = sys.argv[1]
runtime = next(r for r in json.load(open(sys.argv[2]))["runtimes"] if r["name"] == name)
for env in runtime.get("envVars", []):
    print(env["name"] + "=" + env["value"])
' "$RUNTIME" "$MANIFEST")
while IFS='=' read -r key value; do
  [ -n "$key" ] || continue
  [ -n "${!key:-}" ] || export "$key=$value"
done <<<"$RUNTIME_ENV"

# The services and the other agents are on localhost, on the ports in scripts/local/ports.sh (which sets SERVICES_URL).
# The user for requests that send no userId (an IDE's test panel sends only a prompt): user.id on the spans, and the
# user the picks are saved under. Set VEGASEATS_USER_ID to use your own.
export VEGASEATS_USER_ID=${VEGASEATS_USER_ID:-local-dev}
# The dish photos (the Menu agent's image URLs), unless IMAGES_BASE_URL is set.
# - With the in-memory stand-in (VEGASEATS_SERVICES=standin, run-local.sh): the photos in scripts/local/dish-images/, which
#   the stand-in serves under /images/; without them, no photos (IMAGES_BASE_URL=none): no photo links, no fetches.
# - With the real services (run-cloud.sh): the deployed ones, <chat-url>images/ of the account your AWS credentials are
#   for (the agent signs each URL with the Web stack's key, which those credentials must be able to read; with
#   --tunnel-profile, that profile reads both: VEGASEATS_PHOTOS_PROFILE).
photo=$(cd "$ROOT/scripts/local/dish-images" 2>/dev/null && find dishes -name '*.jpg' -print -quit 2>/dev/null || true)
if [ "$RUNTIME" = menu ] && [ -z "${IMAGES_BASE_URL:-}" ]; then
  if [ "${VEGASEATS_SERVICES:-standin}" = standin ]; then
    if [ -n "$photo" ] && curl -fs -o /dev/null -m 3 "$SERVICES_URL/images/$photo"; then
      export IMAGES_BASE_URL="$SERVICES_URL/images/"
    else
      export IMAGES_BASE_URL=none
      echo "No photos in scripts/local/dish-images/: the dishes are shown without photos (run-cloud.sh uses the deployed ones)." >&2
    fi
  elif chat_url=$(aws ssm get-parameter ${VEGASEATS_PHOTOS_PROFILE:+--profile "$VEGASEATS_PHOTOS_PROFILE"} \
      --region "$AWS_REGION" --name "/vegaseats/${VEGASEATS_ENV:-dev}/chat-url" \
      --query Parameter.Value --output text 2>/dev/null) && [ -n "$chat_url" ]; then
    export IMAGES_BASE_URL="${chat_url}images/"
    echo "The Menu agent uses the deployed photos at $IMAGES_BASE_URL" >&2
  else
    export IMAGES_BASE_URL=none
    echo "These credentials can't read the deployed photos' URL (/vegaseats/${VEGASEATS_ENV:-dev}/chat-url): the dishes are shown without photos. From an IDE, give run-cloud.sh --tunnel-profile <your profile>." >&2
  fi
fi
if [ "$RUNTIME" = concierge ]; then
  export FINDER_URL=${FINDER_URL:-http://localhost:$FINDER_PORT/invocations}
  export DIETARY_URL=${DIETARY_URL:-http://localhost:$DIETARY_PORT/invocations}
  export MENU_URL=${MENU_URL:-http://localhost:$MENU_PORT/invocations}
  # The Recommender is reached through recommendation-svc (POST /recommendations); the stand-in finds it on
  # RECOMMENDER_URL, which scripts/local/run.sh sets.
fi

# Name the agent the way AgentCore does in AWS: service.name=vegaseats_<runtime>.DEFAULT in OTEL_RESOURCE_ATTRIBUTES,
# with OTEL_SERVICE_NAME unset. An IDE's .env.omni sets OTEL_SERVICE_NAME to the first runtime in agentcore.json for
# every process, and Strands TypeScript also uses that variable as gen_ai.system, so drop it. Local only: the deployed
# runtimes get their name from AgentCore. Later keys win, so ours come last.
unset OTEL_SERVICE_NAME
export OTEL_RESOURCE_ATTRIBUTES="${OTEL_RESOURCE_ATTRIBUTES:+$OTEL_RESOURCE_ATTRIBUTES,}service.name=vegaseats_${RUNTIME}.DEFAULT,service.namespace=vegaseats,deployment.environment=local"

cd "$CODE_LOCATION"

case "$RUNTIME_VERSION" in
  PYTHON_*)
    command -v uv >/dev/null 2>&1 || { echo "uv is required: https://docs.astral.sh/uv/" >&2; exit 1; }
    uv sync --frozen
    # Load ADOT the zero-code way: its sitecustomize dir on PYTHONPATH, which is exactly what
    # `opentelemetry-instrument` does, and reaches any child process the server starts. A host
    # tracing tool may have injected it already: only add it when it is missing, since it cannot
    # resolve the venv through this script.
    AUTO_INSTR=$(echo .venv/lib/python*/site-packages/opentelemetry/instrumentation/auto_instrumentation)
    if [ -f "$AUTO_INSTR/sitecustomize.py" ] && [[ ":${PYTHONPATH:-}:" != *":$PWD/$AUTO_INSTR:"* ]]; then
      export PYTHONPATH="$PWD/$AUTO_INSTR${PYTHONPATH:+:$PYTHONPATH}"
    fi
    # `main.py` -> `main:app`.
    exec .venv/bin/python -m uvicorn "${ENTRYPOINT%.*}:app" --host 127.0.0.1 --port "$PORT"
    ;;
  NODE_*)
    RUN=(npm)
    if command -v mise >/dev/null 2>&1; then RUN=(mise exec node@22 -- npm); fi
    [ -d node_modules ] || "${RUN[@]}" ci
    "${RUN[@]}" run build
    # `npm start` already loads the ADOT Node auto-instrumentation and reads PORT and BIND_HOST.
    PORT="$PORT" BIND_HOST=127.0.0.1 exec "${RUN[@]}" start
    ;;
  *)
    echo "Unsupported runtimeVersion for $RUNTIME: $RUNTIME_VERSION" >&2
    exit 1
    ;;
esac
