# The local run's ports, for scripts/run-local.sh and scripts/run-cloud.sh (scripts/local/*). Sourced, not run.
#
# One number sets them all: the Concierge's port, and the next five after it.
#   Concierge 18081, Finder 18082, Dietary 18083, Recommender 18084, Menu 18085, services 18086
# (the services are the in-memory stand-in, or the tunnel to your account with scripts/run-cloud.sh).
# The Concierge's port is, in order: --port (VEGASEATS_PORT); the port set in the Omni IDE extension for this project
# (devServerPort in <workspace>/.omni/server-config.json), so the agent Omni calls is the Concierge; else 18081.
# shellcheck shell=bash

# The repository this file is in: our processes run inside it.
LOCAL_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)  # scripts/local/ports.sh -> the repository

# Omni's configurations that may hold the port, most specific first: the workspace Omni started us in
# (omni.workspace.path, which it puts in OTEL_RESOURCE_ATTRIBUTES), then each folder from this repository up.
omni_configs() {
  local dir
  dir=$(printf '%s' "${OTEL_RESOURCE_ATTRIBUTES:-}" | tr ',' '\n' | sed -n 's/^ *omni\.workspace\.path=//p' | head -1)
  [ -n "$dir" ] && [ -f "$dir/.omni/server-config.json" ] && echo "$dir/.omni/server-config.json"
  dir=$LOCAL_ROOT
  while :; do
    [ -f "$dir/.omni/server-config.json" ] && echo "$dir/.omni/server-config.json"
    [ "$dir" = / ] && return 0
    dir=$(dirname "$dir")
  done
}
# The port in an Omni configuration: exit 1 without one (or unreadable), 2 when it isn't a whole number from 1024 to
# 65529 (the range the ports below need).
omni_port() {
  python3 -c 'import json, sys
try:
    port = json.load(open(sys.argv[1])).get("devServerPort")
except Exception:
    sys.exit(1)
if port is None or port == "":
    sys.exit(1)
if isinstance(port, bool):
    sys.exit(2)
try:
    number = float(str(port).strip())
except ValueError:
    sys.exit(2)
if number != int(number) or not 1024 <= number <= 65529:
    sys.exit(2)
print(int(number))' "$1" 2>/dev/null
}
# Set once, by the first script; the scripts it starts (each agent, the tunnel, --stop) inherit it.
if [ -z "${VEGASEATS_PORT:-}" ]; then
  VEGASEATS_PORT_FROM=
  while IFS= read -r config; do
    rc=0
    port=$(omni_port "$config") || rc=$?
    if [ "$rc" = 2 ]; then
      # Skipped, not fatal: --stop must still work to clean up a run left behind.
      echo "Ignoring the port in Omni's configuration ($config): not a whole number from 1024 to 65529, such as 18081; set it in Omni." >&2
      continue
    fi
    if [ "$rc" = 0 ]; then
      VEGASEATS_PORT=$port VEGASEATS_PORT_FROM="Omni's configuration ($config)"
      echo "Port $VEGASEATS_PORT for the Concierge, from $VEGASEATS_PORT_FROM; --port sets another." >&2
      break
    fi
  done <<<"$(omni_configs)"
  export VEGASEATS_PORT=${VEGASEATS_PORT:-18081} VEGASEATS_PORT_FROM
fi

BASE_PORT=$VEGASEATS_PORT
case "$BASE_PORT" in
  ''|*[!0-9]*|0*) echo "The port must be a number such as 18081 (got '$BASE_PORT')." >&2; exit 2 ;;
esac
if [ "$BASE_PORT" -lt 1024 ] || [ "$BASE_PORT" -gt 65529 ]; then
  echo "The port must be between 1024 and 65529 (got $BASE_PORT${VEGASEATS_PORT_FROM:+, from $VEGASEATS_PORT_FROM})." >&2
  exit 2
fi
CONCIERGE_PORT=$BASE_PORT
FINDER_PORT=$((BASE_PORT + 1))
DIETARY_PORT=$((BASE_PORT + 2))
RECOMMENDER_PORT=$((BASE_PORT + 3))
MENU_PORT=$((BASE_PORT + 4))
SERVICES_PORT=$((BASE_PORT + 5))
# The region: VegasEats runs in us-east-1, as in scripts/deploy.sh. VEGASEATS_REGION, not AWS_REGION, which a shell
# often has set for other work; the agents (Bedrock, SSM) get it as AWS_REGION.
export AWS_REGION=${VEGASEATS_REGION:-us-east-1} AWS_DEFAULT_REGION=${VEGASEATS_REGION:-us-east-1}

# The services, always on their port: a SERVICES_URL left in the environment (e.g. from older instructions) is not used.
if [ -n "${SERVICES_URL:-}" ] && [ "$SERVICES_URL" != "http://localhost:$SERVICES_PORT" ]; then
  echo "Ignoring SERVICES_URL=$SERVICES_URL: the services are on http://localhost:$SERVICES_PORT (--port sets it)." >&2
fi
export SERVICES_URL="http://localhost:$SERVICES_PORT"
# Whether services already answer there (the stand-in or a tunnel started in another terminal).
services_up() { curl -fs -o /dev/null -m 3 "$SERVICES_URL/restaurants/health"; }

# What runs on each port, in order, for messages and checks.
LOCAL_PORTS="concierge:$CONCIERGE_PORT finder:$FINDER_PORT dietary:$DIETARY_PORT recommender:$RECOMMENDER_PORT menu:$MENU_PORT services:$SERVICES_PORT"

# The port a name in LOCAL_PORTS runs on.
port_of() {
  local entry
  for entry in $LOCAL_PORTS; do
    [ "${entry%%:*}" = "$1" ] && { echo "${entry##*:}"; return 0; }
  done
  return 1
}

# Whether 127.0.0.1:<port> is free to listen on. A real bind, so it also catches a listener this user can't see. With
# SO_REUSEADDR, as the agents' servers bind: connections just closed (TIME_WAIT) don't count, only a listener does.
port_free() {
  python3 -c 'import socket, sys
s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try:
    s.bind(("127.0.0.1", int(sys.argv[1])))
except OSError:
    sys.exit(1)' "$1"
}

# The PIDs listening on <port> that this user can see. Without lsof or ss a run would look foreign, and --stop would
# find nothing: say so instead.
if ! command -v lsof >/dev/null 2>&1 && ! command -v ss >/dev/null 2>&1; then
  echo "The local scripts need lsof or ss to see which programs hold the ports: install one (lsof, or iproute2 for ss)." >&2
  exit 1
fi
port_pids() {
  if command -v lsof >/dev/null 2>&1; then
    lsof -t -nP -iTCP:"$1" -sTCP:LISTEN 2>/dev/null | sort -u
  elif command -v ss >/dev/null 2>&1; then
    ss -ltnpH "sport = :$1" 2>/dev/null | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u
  fi
}

# The working directory of <pid> (Linux /proc, else lsof as on macOS).
pid_cwd() {
  if [ -e "/proc/$1/cwd" ]; then
    readlink "/proc/$1/cwd" 2>/dev/null
  else
    lsof -a -p "$1" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' | head -1
  fi
}

# Whether <pid> is part of this demo's local run: an agent (uvicorn main:app, or the Recommender's node dist/main.js),
# the services stand-in (scripts/local/services.py) or the services tunnel (session-manager-plugin), running in this
# repository. Both must hold, so another project's FastAPI or Node server, or another SSM port-forward, is never taken
# for ours, and never stopped by --stop.
ours() {
  case "$(ps -o command= -p "$1" 2>/dev/null)" in
    *"uvicorn main:app"*|*"local/services.py"*|*"dist/main.js"*|*"session-manager-plugin"*) ;;
    *) return 1 ;;
  esac
  case "$(pid_cwd "$1")/" in
    "$LOCAL_ROOT"/*) return 0 ;;
  esac
  return 1
}

# Check the given names' ports (default: all) before starting anything. Prints what's wrong and how to fix it, and
# returns 1, if any is taken.
check_ports() {
  local names=${*:-concierge finder dietary recommender menu services} name port pid what ourselves=0 others=0
  for name in $names; do
    port=$(port_of "$name")
    pid=$(port_pids "$port" | head -1)
    # Free only if nothing listens on it at all: a bind on 127.0.0.1 can succeed next to a listener on ::1 or *
    # (macOS), which would then answer our ready check.
    [ -z "$pid" ] && port_free "$port" && continue
    if [ -n "$pid" ] && ours "$pid"; then
      ourselves=1
      echo "Port $port ($name) is taken by another VegasEats local run (pid $pid)." >&2
    else
      others=1
      what=${pid:+pid $pid, $(ps -o command= -p "$pid" | cut -c1-70)}
      [ -n "$what" ] || what="a process this user can't see (another user's, or root's)"
      echo "Port $port ($name) is taken by $what." >&2
    fi
  done
  [ "$ourselves$others" = 00 ] && return 0
  local stop="${VEGASEATS_SCRIPT:-scripts/run-local.sh} --stop"
  [ "$BASE_PORT" = 18081 ] || stop="$stop --port $BASE_PORT"
  echo >&2
  [ "$ourselves" = 0 ] || echo "  To stop that run (all of it) if it was left running: $stop" >&2
  if [ -n "${VEGASEATS_PORT_FROM:-}" ]; then
    echo "  To use other ports: change the port in Omni's configuration (now $BASE_PORT), e.g. to 19081 for 19081-19086" >&2
  else
    echo "  To use other ports: --port <number>, e.g. --port 19081 for 19081-19086 (an IDE then needs its port set to 19081)" >&2
  fi
  return 1
}
