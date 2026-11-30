#!/usr/bin/env bash
# Run the five agents on this machine against the real services in your AWS account (DynamoDB, Aurora, their spans),
# through an SSM Session Manager tunnel to the services' internal load balancer. No Docker. Needs the VegasEats stacks
# deployed to the account, with the Network stack deployed with -c localTunnel=true (the tunnel instance); the AWS CLI
# and its Session Manager plugin; and AWS credentials that can read /vegaseats/<env>/* in SSM and start SSM sessions.
# For the in-memory stand-in instead, see scripts/run-local.sh.
#
# Usage: scripts/run-cloud.sh [--port <number>] [--tunnel-profile <name>] [--tunnel-only] [--stop [--dry-run]]
#   --port <number>          the Concierge's port, or VEGASEATS_PORT (default: the port set in the Omni IDE
#                            extension for this project, else 18081); the others follow it: Concierge 18081, Finder 18082, Dietary 18083,
#                            Recommender 18084, Menu 18085, services 18086
#   --tunnel-profile <name>  open the tunnel with this AWS profile (from ~/.aws on this machine) instead of the
#                            credentials in the environment: for an IDE whose credentials can't use SSM. The agents
#                            keep the IDE's credentials.
#   --tunnel-only            only open the tunnel, and hold it until Ctrl-C (then start the agents with
#                            scripts/run-local.sh, which uses it)
#   --stop                   stop a run left running (the IDE or terminal closed without stopping it); --dry-run
#                            shows it
#   --help                   this help
#
# Recommendations go through the deployed recommendation-svc to the deployed Recommender agent (the local one is
# started but not called), and the picks are saved in the account. VEGASEATS_ENV (default dev) and VEGASEATS_REGION
# (default us-east-1) pick the deployment.
exec "$(dirname "$0")/local/run.sh" cloud "$@"
