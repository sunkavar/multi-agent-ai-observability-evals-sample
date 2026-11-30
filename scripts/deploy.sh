#!/usr/bin/env bash
# Deploy the VegasEats code in this folder to an AWS account: the services (the Services stack) and the agents.
#
# Usage: AWS_PROFILE=<profile> scripts/deploy.sh [all|services|agents] [--dry-run] [--yes]
#   all (default)  the Services stack, then the Agents stack
#   services       the VegasEats-<env>-Services stack: the four ECS services (services/*) and their settings
#   agents         the VegasEats-<env>-Agents stack: the five agents (app/*, settings from agentcore/agentcore.json)
#   --dry-run      check the account and show the plan (a cdk diff of the stacks); deploy nothing
#   --yes          don't ask before deploying
#
# It deploys the files in this folder as they are, committed or not, and the last deploy wins: on a shared account,
# deploy merged main. It only updates an existing environment: set one up first (docs/deploy/README.md).
# The other infra stacks (Network, Data, Database, Web, Traffic) are deployed with `npx cdk` from infra/.
#
# Environment: AWS credentials for the account (AWS_PROFILE or any other source), VEGASEATS_ENV (default dev),
# VEGASEATS_REGION (default us-east-1, as in the local scripts; the shell's AWS_REGION is ignored).
# Needs the AWS CLI, Node 20+ (mise is used when installed), and Docker with ARM64 builds (the service and agent images).
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

WHAT=all DRY_RUN=0 YES=0
for arg in "$@"; do
  case "$arg" in
    all|services|agents) WHAT=$arg ;;
    --dry-run) DRY_RUN=1 ;;
    --yes) YES=1 ;;
    -h|--help) awk 'NR == 1 { next } /^#/ { sub(/^# ?/, ""); print; next } { exit }' "$0"; exit 0 ;;
    *) echo "deploy: unknown argument '$arg' (see --help)" >&2; exit 2 ;;
  esac
done

ENV_NAME=${VEGASEATS_ENV:-dev}
export AWS_REGION=${VEGASEATS_REGION:-us-east-1} AWS_DEFAULT_REGION=${VEGASEATS_REGION:-us-east-1}
PREFIX="VegasEats-$ENV_NAME"

NODE=()  # expanded as ${NODE[@]+"${NODE[@]}"}: bash 3.2 (macOS) treats an empty array as unset under set -u
if command -v mise >/dev/null 2>&1; then NODE=(mise exec node@22 --); fi
die() { echo "deploy: $*" >&2; exit 1; }

# --- Checks ---
command -v aws >/dev/null || die "the AWS CLI is not installed"
major=$(${NODE[@]+"${NODE[@]}"} node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0)
[ "$major" -ge 20 ] || die "Node 20 or later is needed (found ${major}); install it, or mise to use node@22"
if [ "$DRY_RUN" = 0 ]; then
  docker info >/dev/null 2>&1 || die "Docker is not running; the service and agent images are built on this machine"
fi

IDENTITY=$(aws sts get-caller-identity --output text --query '[Account,Arn]') ||
  die "no working AWS credentials (set AWS_PROFILE)"
ACCOUNT=${IDENTITY%%$'\t'*} CALLER=${IDENTITY#*$'\t'}
aws cloudformation describe-stacks --stack-name "$PREFIX-Network" >/dev/null 2>&1 ||
  die "no $PREFIX-Network stack in $ACCOUNT/$AWS_REGION: set it up first (docs/deploy/README.md)"

COMMIT=$(git rev-parse --short HEAD 2>/dev/null || echo "not a git checkout")
CHANGED=$(git status --porcelain 2>/dev/null | grep -vc '^??' || true)

STACKS=()
[ "$WHAT" != agents ] && STACKS+=("$PREFIX-Services")
[ "$WHAT" != services ] && STACKS+=("$PREFIX-Agents")
echo "Account:  $ACCOUNT ($CALLER)"
echo "Region:   $AWS_REGION   environment: $ENV_NAME"
echo "Code:     $COMMIT$([ "$CHANGED" -gt 0 ] && echo " plus $CHANGED changed file(s) not committed")"
echo "Deploys:  ${STACKS[*]}"
if [ "$DRY_RUN" = 0 ] && [ "$YES" = 0 ]; then
  read -r -p "Deploy to account $ACCOUNT? [y/N] " answer || answer=  # no terminal or end of input: don't deploy
  [ "$answer" = y ] || [ "$answer" = Y ] || die "stopped"
fi

# --- The infra CDK app ---
[ -d infra/node_modules ] || (cd infra && ${NODE[@]+"${NODE[@]}"} npm ci --no-audit --no-fund)

# Only these stacks (--exclusively); the Network stack keeps the AZs it was built with.
CDK=(${NODE[@]+"${NODE[@]}"} npx cdk)
CDK_ARGS=("${STACKS[@]}" --exclusively -c "envName=$ENV_NAME")
if [ "$DRY_RUN" = 1 ]; then
  echo "== cdk diff ${STACKS[*]}"
  (cd infra && "${CDK[@]}" diff "${CDK_ARGS[@]}")
else
  echo "== Deploying ${STACKS[*]}"
  approval=()
  [ "$YES" = 1 ] && approval=(--require-approval never)
  (cd infra && "${CDK[@]}" deploy "${CDK_ARGS[@]}" ${approval[@]+"${approval[@]}"})
fi

if [ "$DRY_RUN" = 0 ]; then
  CHAT_URL=$(aws ssm get-parameter --name "/vegaseats/$ENV_NAME/chat-url" --query Parameter.Value --output text \
    2>/dev/null || true)
  echo "Done. Check it with: scripts/smoke.sh ${CHAT_URL:-<chat-url>}"
fi
