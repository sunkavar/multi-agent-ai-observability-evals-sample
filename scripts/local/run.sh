#!/usr/bin/env bash
# The local run behind scripts/run-local.sh (MODE local: the in-memory services stand-in) and
# scripts/run-cloud.sh (MODE cloud: the real services in your AWS account, through the SSM tunnel). Not run
# directly: see those two scripts for the options.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
cd "$ROOT"

MODE=$1
shift
SCRIPT=scripts/run-local.sh
[ "$MODE" = local ] || SCRIPT=scripts/run-cloud.sh
export VEGASEATS_SCRIPT=$SCRIPT  # for the messages in scripts/local/ports.sh

usage() {
  sed -n '/^# Usage:/,/^# *$/p' "$SCRIPT" | sed 's/^# \{0,1\}//' >&2
  exit "${1:-2}"
}
AGENTS="concierge finder dietary recommender menu"
STOP='' DRY_RUN='' TUNNEL_ONLY='' TUNNEL_PROFILE=''
while [ "$#" -gt 0 ]; do
  case "$1" in
    --port) [ -n "${2:-}" ] || usage; export VEGASEATS_PORT=$2; shift 2 ;;
    --port=?*) export VEGASEATS_PORT=${1#--port=}; shift ;;
    --stop) STOP=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --tunnel-only) [ "$MODE" = cloud ] || { echo "--tunnel-only is for scripts/run-cloud.sh" >&2; usage; }
      TUNNEL_ONLY=1; shift ;;
    --tunnel-profile|--tunnel-profile=?*)
      [ "$MODE" = cloud ] || { echo "--tunnel-profile is for scripts/run-cloud.sh" >&2; usage; }
      if [ "$1" = --tunnel-profile ]; then
        [ -n "${2:-}" ] || usage; TUNNEL_PROFILE=$2; shift 2
      else
        TUNNEL_PROFILE=${1#--tunnel-profile=}; shift
      fi ;;
    -h|--help) usage 0 ;;
    *) echo "Unknown option: $1" >&2; usage ;;
  esac
done
[ -z "$DRY_RUN" ] || [ -n "$STOP" ] || { echo "--dry-run goes with --stop" >&2; usage; }
# shellcheck source=scripts/local/ports.sh
. scripts/local/ports.sh

if [ -n "$STOP" ]; then
  exec scripts/local/stop.sh ${DRY_RUN:+--dry-run}
fi
if [ -n "$TUNNEL_ONLY" ]; then
  exec scripts/local/tunnel.sh ${TUNNEL_PROFILE:+--profile "$TUNNEL_PROFILE"}
fi

if [ -f .env.omni ]; then
  # Omni's collector settings and token (a process started without them is rejected with 401); the token changes
  # whenever the collector restarts, so start again after restarting the IDE. It may expand an unset $PYTHONPATH.
  set +u
  # shellcheck disable=SC1091
  . ./.env.omni
  set -u
fi

# A tunnel already open on the services port (run-cloud.sh --tunnel-only in another terminal) is used as is.
tunnel_open() {
  local pid
  pid=$(port_pids "$SERVICES_PORT" | head -1)
  [ -n "$pid" ] && ours "$pid" && case "$(ps -o command= -p "$pid")" in *session-manager-plugin*) ;; *) false ;; esac
}
REUSE=
if services_up; then
  if [ "$MODE" = local ] || tunnel_open; then REUSE=1; fi
fi

# Every port first, so nothing starts when one is taken (an earlier run's agent would otherwise answer for a new one).
if [ -z "$REUSE" ]; then
  check_ports || exit 1
else
  # shellcheck disable=SC2086  # a list of names
  check_ports $AGENTS || exit 1
fi

# SIGINT to the whole group, not SIGTERM: the Recommender's server waits on SIGTERM but stops on SIGINT, like Ctrl-C.
# Anything still up 5 s later (the Dietary can hang on shutdown) is killed.
stop_all() {
  trap - EXIT
  trap '' INT TERM  # keep running through our own signal so the KILL below still happens
  kill -INT 0 2>/dev/null || true
  sleep 5
  kill -KILL 0 2>/dev/null || true
}
trap stop_all EXIT INT TERM
PIDS=() NAMES=()  # what each PID is: a pipe's $! is its sed, which ends as soon as the program before it does

# Which services the agents get: the in-memory stand-in, or the real ones in AWS (a tunnel). agent.sh picks the dish
# photos from it: local photos with the stand-in, the deployed ones with AWS.
if [ "$MODE" = cloud ] || { [ -n "$REUSE" ] && tunnel_open; }; then
  export VEGASEATS_SERVICES=aws
else
  export VEGASEATS_SERVICES=standin
fi

# --tunnel-profile also reads the deployed dish photos: their URL (SSM) and the Menu agent's signing key, which an
# IDE's credentials usually can't read either. Only for those: the agents keep the environment's credentials otherwise.
[ -z "$TUNNEL_PROFILE" ] || export VEGASEATS_PHOTOS_PROFILE=$TUNNEL_PROFILE

if [ -n "$REUSE" ]; then
  echo "Using the services already answering on $SERVICES_URL."
elif [ "$MODE" = cloud ]; then
  # Process substitution, not a pipe, so $! is the tunnel's PID (a pipe's $! would be sed's).
  scripts/local/tunnel.sh ${TUNNEL_PROFILE:+--profile "$TUNNEL_PROFILE"} > >(sed -u "s/^/[tunnel] /") 2>&1 &
  PIDS+=("$!") NAMES+=(tunnel)
  for _ in $(seq 60); do
    services_up && break
    kill -0 "${PIDS[0]}" 2>/dev/null || { echo "The tunnel to the services did not start (see [tunnel] above)." >&2; exit 1; }
    sleep 1
  done
  services_up || { echo "The services don't answer through the tunnel on $SERVICES_URL." >&2; exit 1; }
else
  # The dish photos and thumbnails the stand-in serves (gitignored): unzipped when missing or older than the zip.
  photos=scripts/local/dish-images
  if [ ! -f "$photos/.unzipped" ] || [ data/dish-images.zip -nt "$photos/.unzipped" ]; then
    command -v unzip >/dev/null 2>&1 || { echo "unzip isn't installed: install it to unpack data/dish-images.zip." >&2; exit 1; }
    echo "Unzipping the dish photos into $photos/"
    mkdir -p "$photos" && unzip -q -o data/dish-images.zip -d "$photos" && touch "$photos/.unzipped"
  fi
  echo "Starting the in-memory services stand-in on :$SERVICES_PORT (no service spans)"
  RECOMMENDER_URL="http://localhost:$RECOMMENDER_PORT/invocations" \
    uv run -q --no-project --python 3.12 --with tzdata python scripts/local/services.py --port "$SERVICES_PORT" 2>&1 |
    sed -u "s/^/[services] /" &
  PIDS+=("$!") NAMES+=(services)
  for _ in $(seq 60); do
    services_up && break
    sleep 0.5
  done
  services_up || { echo "The services stand-in did not start on :$SERVICES_PORT." >&2; exit 1; }
fi
if [ "$MODE" = cloud ]; then
  echo "The real services in your AWS account, through $SERVICES_URL. Recommendations go through the deployed"
  echo "recommendation-svc to the deployed Recommender agent, not the local one; the picks are saved in the account."
fi

start_agent() {
  scripts/local/agent.sh "$1" 2>&1 | sed -u "s/^/[$1] /" &
  PIDS+=("$!") NAMES+=("$1")
}

# The name of the first one that has stopped, if any.
stopped() {
  local i
  for i in "${!PIDS[@]}"; do
    kill -0 "${PIDS[$i]}" 2>/dev/null || { echo "${NAMES[$i]}"; return 0; }
  done
  return 1
}

# Wait until each of the given agents answers /ping. The first start installs each agent's dependencies, which takes
# a few minutes. One that stops while starting stops the run at once.
wait_ready() {
  local name port
  for name in "$@"; do
    port=$(port_of "$name")
    for _ in $(seq 300); do
      curl -fs -o /dev/null "http://localhost:$port/ping" && break
      if gone=$(stopped); then echo "$gone stopped while starting (see [$gone] above)." >&2; exit 1; fi
      sleep 1
    done
    curl -fs -o /dev/null "http://localhost:$port/ping" || { echo "$name did not start on :$port" >&2; exit 1; }
  done
}

# The sub-agents first, the Concierge only once they all answer: an IDE (e.g. Omni) sends its first request as soon
# as the Concierge answers its health check, and a sub-agent still starting (the Dietary agent's CrewAI is slow to
# load) would refuse the Concierge's call, so the turn would fail with "the search hit a snag".
SUBAGENTS=$(printf '%s\n' $AGENTS | grep -vx concierge | tr '\n' ' ')
for name in $SUBAGENTS; do start_agent "$name"; done
wait_ready $SUBAGENTS
start_agent concierge
wait_ready concierge
ready=
for name in $AGENTS; do ready="$ready $name :$(port_of "$name"),"; done
echo "Ready:${ready%,}; services $SERVICES_URL. Stop with Ctrl-C."
echo "Talk to the Concierge: http://localhost:$CONCIERGE_PORT/invocations"

# Return when the first one exits; the EXIT trap then stops the rest. A poll, not `wait -n`, which needs bash 4.3
# (macOS ships 3.2).
while ! stopped >/dev/null; do
  sleep 1
done
