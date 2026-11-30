#!/usr/bin/env bash
# Fetch <path> from the internal ALB, from inside the VPC, using a one-off Fargate task.
# Usage: scripts/probe.sh <envName> <path> [json-body]     e.g. scripts/probe.sh dev "/restaurants/health"
set -euo pipefail
if [ "$#" -lt 2 ]; then echo "Usage: scripts/probe.sh <envName> <path> [json-body]" >&2; exit 2; fi
ENV_NAME="$1"; URL_PATH="$2"
STACK="VegasEats-${ENV_NAME}-Services"
CLUSTER="vegaseats-${ENV_NAME}"
BASE=$(aws ssm get-parameter --name "/vegaseats/${ENV_NAME}/services-url" --query Parameter.Value --output text)
out() { aws cloudformation describe-stacks --stack-name "$STACK" --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
SUBNETS=$(out ProbeSubnets); SG=$(out ProbeSecurityGroupId)
BODY="${3:-}"
OVERRIDES=$(python3 -c 'import json,sys
url, body = sys.argv[1], sys.argv[2]
cmd = ["curl", "-s", "-w", "\nHTTP %{http_code}\n"] + (["-X", "POST", "-H", "Content-Type: application/json", "-d", body] if body else []) + [url]
print(json.dumps({"containerOverrides": [{"name": "curl", "command": cmd}]}))' "${BASE}${URL_PATH}" "$BODY")
TASK=$(aws ecs run-task --cluster "$CLUSTER" --launch-type FARGATE --task-definition "vegaseats-${ENV_NAME}-probe" \
  --network-configuration "awsvpcConfiguration={subnets=[${SUBNETS}],securityGroups=[${SG}],assignPublicIp=DISABLED}" \
  --overrides "$OVERRIDES" --query 'tasks[0].taskArn' --output text)
if [ -z "$TASK" ] || [ "$TASK" = "None" ]; then echo "probe: run-task did not start a task" >&2; exit 1; fi
aws ecs wait tasks-stopped --cluster "$CLUSTER" --tasks "$TASK"
aws logs get-log-events --log-group-name "/ecs/vegaseats-${ENV_NAME}/probe" \
  --log-stream-name "probe/curl/${TASK##*/}" --query 'events[].message' --output text
