#!/usr/bin/env bash
# Stop a VegasEats local run that was left running, e.g. after the IDE, the extension or the terminal was closed
# without stopping it. It stops only this demo's processes on the local ports (the agents, the services stand-in, the
# services tunnel) and never anything else; another program on those ports is only reported.
#
# Usage: scripts/local/stop.sh [--dry-run]   run by `--stop` of scripts/run-local.sh and scripts/run-cloud.sh,
#   on the ports from scripts/local/ports.sh (--port, or the port set in Omni, else 18081); --dry-run only shows it.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
cd "$ROOT"

DRY_RUN=
while [ "$#" -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    *) echo "Usage: scripts/local/stop.sh [--dry-run]" >&2; exit 2 ;;
  esac
done
# shellcheck source=scripts/local/ports.sh
. scripts/local/ports.sh

STOP=()
for entry in $LOCAL_PORTS; do
  name=${entry%%:*} port=${entry##*:}
  for pid in $(port_pids "$port"); do
    if ours "$pid"; then
      echo "$name on :$port: pid $pid ($(ps -o command= -p "$pid" | cut -c1-70))"
      STOP+=("$pid")
    else
      echo "$name on :$port: pid $pid is not part of VegasEats ($(ps -o command= -p "$pid" | cut -c1-50)); left running"
    fi
  done
  if [ -z "$(port_pids "$port")" ] && ! port_free "$port"; then
    echo "$name on :$port: taken by a process this user can't see (another user's, or root's); left running"
  fi
done

if [ "${#STOP[@]}" -eq 0 ]; then
  echo "No VegasEats local run on ports $CONCIERGE_PORT-$SERVICES_PORT."
  exit 0
fi
[ -z "$DRY_RUN" ] || { echo "Dry run: nothing stopped."; exit 0; }

# SIGINT first, like Ctrl-C (the Recommender stops on it, not on SIGTERM); anything still up 5 s later is killed.
kill -INT "${STOP[@]}" 2>/dev/null || true
for _ in $(seq 10); do
  alive=0
  for pid in "${STOP[@]}"; do if kill -0 "$pid" 2>/dev/null; then alive=1; fi; done
  [ "$alive" = 0 ] && break
  sleep 0.5
done
for pid in "${STOP[@]}"; do if kill -0 "$pid" 2>/dev/null; then kill -KILL "$pid" 2>/dev/null || true; fi; done
echo "Stopped ${#STOP[@]} process(es)."
still=
for entry in $LOCAL_PORTS; do
  if [ -n "$(port_pids "${entry##*:}")" ] || ! port_free "${entry##*:}"; then still="$still ${entry##*:}"; fi
done
if [ -z "$still" ]; then
  echo "Ports $CONCIERGE_PORT-$SERVICES_PORT are free for a new run."
else
  if [ -n "${VEGASEATS_PORT_FROM:-}" ]; then
    echo "Still taken:$still. Set another port in Omni's configuration for the next run." >&2
  else
    echo "Still taken:$still. Start the next run with --port <another number>." >&2
  fi
  exit 1
fi
