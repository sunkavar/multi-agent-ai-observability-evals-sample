#!/usr/bin/env bash
# Run VegasEats on this machine: the five agents, and an in-memory stand-in for the four services (no Docker, no AWS
# resources besides Bedrock). Use it as an IDE's start command (e.g. the Omni IDE extension's): everything the IDE puts
# in its environment, such as its collector settings and AWS credentials, then reaches all five agents. To use the real
# services in your AWS account instead of the stand-in, see scripts/run-cloud.sh.
#
# Usage: scripts/run-local.sh [--port <number>] [--stop [--dry-run]]
#   --port <number>  the Concierge's port, or VEGASEATS_PORT (default: the port set in the Omni IDE extension for this
#                    project, else 18081); the others follow it: Concierge 18081, Finder 18082, Dietary 18083, Recommender 18084,
#                    Menu 18085, services 18086
#   --stop           stop a run left running (the IDE or terminal closed without stopping it); --dry-run shows it
#   --help           this help
#
# Ctrl-C, or any one agent stopping, stops them all. If one of the ports is taken, it says by what and stops before
# starting anything. Services already answering on the services port (scripts/run-cloud.sh --tunnel-only) are
# used instead of the stand-in.
exec "$(dirname "$0")/local/run.sh" local "$@"
