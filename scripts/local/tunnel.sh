#!/usr/bin/env bash
# Forward a local port to the VegasEats services in your AWS account, so agents running locally can call the real
# services (DynamoDB, Aurora, their spans) instead of the in-memory stand-in. No Docker: one SSM Session Manager
# port-forward through the account's tunnel instance to the internal ALB.
#
# Usage: scripts/local/tunnel.sh [--profile <name>]   run by scripts/local/run.sh (scripts/run-cloud.sh, or its
#   --tunnel-only); holds the tunnel open until Ctrl-C, on the services port from scripts/local/ports.sh (VEGASEATS_PORT
#   + 5, 18086 by default), where the agents look for the services. --profile: with this AWS profile instead of the
#   credentials in the environment (run-cloud.sh --tunnel-profile).
#
# Needs: the VegasEats stacks deployed to the account, with the Network stack deployed with -c localTunnel=true (the
# tunnel instance); the AWS CLI and the Session Manager plugin
# (https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html);
# credentials allowed to read /vegaseats/<env>/* parameters and call ssm:StartSession. Environment: VEGASEATS_ENV
# (default dev) and VEGASEATS_REGION (default us-east-1; the shell's AWS_REGION is ignored, as in scripts/deploy.sh).
set -euo pipefail
cd "$(dirname "$0")/../.."

# shellcheck source=scripts/local/ports.sh
. scripts/local/ports.sh
PORT=$SERVICES_PORT
check_ports services || exit 1
ENV_NAME=${VEGASEATS_ENV:-dev}
REGION=$AWS_REGION  # from VEGASEATS_REGION (scripts/local/ports.sh)

die() { echo "tunnel: $*" >&2; exit 1; }

# --profile: the tunnel's own AWS profile, for an IDE whose credentials (in the environment, where they would win over
# a profile) can't use SSM. Only this process drops them: the agents keep the IDE's.
PROFILE=
if [ "${1:-}" = --profile ] && [ -n "${2:-}" ]; then
  PROFILE=$2
  unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_SECURITY_TOKEN AWS_CREDENTIAL_EXPIRATION \
    AWS_WEB_IDENTITY_TOKEN_FILE AWS_ROLE_ARN AWS_ROLE_SESSION_NAME AWS_CONTAINER_CREDENTIALS_FULL_URI \
    AWS_CONTAINER_CREDENTIALS_RELATIVE_URI AWS_CONTAINER_AUTHORIZATION_TOKEN AWS_DEFAULT_PROFILE \
    AWS_ENDPOINT_URL AWS_ENDPOINT_URL_STS AWS_ENDPOINT_URL_SSM \
    AWS_CONFIG_FILE AWS_SHARED_CREDENTIALS_FILE  # your own ~/.aws files, where the profile is
  export AWS_PROFILE=$PROFILE
elif [ "$#" -gt 0 ]; then
  echo "Usage: $0 [--profile <name>]" >&2; exit 2
fi

command -v aws >/dev/null || die "the AWS CLI is not installed"
command -v session-manager-plugin >/dev/null || die "the Session Manager plugin is not installed; see
  https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html"
# Not grep -q: it can exit before the list ends, and under pipefail the CLI's SIGPIPE would read as "not found".
if [ -n "$PROFILE" ] && ! aws configure list-profiles 2>/dev/null | grep -xF "$PROFILE" >/dev/null; then
  die "no AWS profile '$PROFILE' in ~/.aws/config or ~/.aws/credentials on this machine ($(hostname))"
fi

# param <key> <variable>: read /vegaseats/<env>/<key> into <variable>. On failure PARAM_ERROR says why: "missing", or
# the AWS CLI's error (e.g. access denied). Not called in $(...), so PARAM_ERROR reaches the caller.
# The value comes from stdout only; stderr is kept apart, since the CLI can warn there even when it succeeds.
PARAM_ERROR=
param() {
  local out err
  err=$(mktemp)
  if out=$(aws ssm get-parameter --region "$REGION" --name "/vegaseats/$ENV_NAME/$1" --query Parameter.Value \
    --output text 2>"$err"); then
    printf -v "$2" '%s' "$out"
    rm -f "$err"
    return 0
  fi
  case "$(cat "$err")" in
    *ParameterNotFound*) PARAM_ERROR=missing ;;
    *) PARAM_ERROR=$(grep -v '^[[:space:]]*$' "$err" | tail -1) ;;
  esac
  rm -f "$err"
  return 1
}

# Credentials that can't read the parameters (e.g. narrowed IDE credentials) are not the same as nothing deployed.
cannot_read() {
  if [ -n "$PROFILE" ]; then
    die "the AWS profile '$PROFILE' (account $ACCOUNT) can't read /vegaseats/$ENV_NAME/$1: $PARAM_ERROR"
  fi
  die "these credentials (account $ACCOUNT) can't read /vegaseats/$ENV_NAME/$1: $PARAM_ERROR
  Started from an IDE? Give the tunnel your own AWS profile: scripts/run-cloud.sh --tunnel-profile <your profile>"
}

if [ -n "$PROFILE" ]; then
  ACCOUNT=$(aws sts get-caller-identity --region "$REGION" --query Account --output text 2>/dev/null) ||
    die "the AWS profile '$PROFILE' has no working credentials: sign in for it (e.g. aws sso login --profile $PROFILE),
  then start again"
else
  ACCOUNT=$(aws sts get-caller-identity --region "$REGION" --query Account --output text 2>/dev/null) ||
    die "no working AWS credentials in this shell (set AWS_PROFILE, or sign in)"
fi
if ! param services-url SERVICES_URL; then
  [ "$PARAM_ERROR" = missing ] || cannot_read services-url
  die "no VegasEats services in account $ACCOUNT ($REGION, environment $ENV_NAME): deploy them first
  (docs/deploy/README.md), or run locally with the stand-in: scripts/run-local.sh"
fi
if ! param local-tunnel-instance-id INSTANCE; then
  [ "$PARAM_ERROR" = missing ] || cannot_read local-tunnel-instance-id
  die "account $ACCOUNT has no tunnel instance: deploy the Network stack with -c localTunnel=true, from infra/:
  npx cdk deploy VegasEats-$ENV_NAME-Network --exclusively -c availabilityZones=<your AZs> -c localTunnel=true"
fi

STATUS=$(aws ssm describe-instance-information --region "$REGION" --filters "Key=InstanceIds,Values=$INSTANCE" \
  --query 'InstanceInformationList[0].PingStatus' --output text 2>/dev/null || true)
[ "$STATUS" = Online ] ||
  die "tunnel instance $INSTANCE is not online in Systems Manager (status: ${STATUS:-unknown}). Right after a deploy it
  takes a few minutes; if it stays offline, reboot it: aws ec2 reboot-instances --instance-ids $INSTANCE"

ALB_HOST=${SERVICES_URL#http://}
ALB_HOST=${ALB_HOST%%/*}
echo "tunnel: localhost:$PORT -> $ALB_HOST:80 via $INSTANCE (account $ACCOUNT, $REGION)"
exec aws ssm start-session --region "$REGION" --target "$INSTANCE" \
  --document-name AWS-StartPortForwardingSessionToRemoteHost \
  --parameters "{\"host\":[\"$ALB_HOST\"],\"portNumber\":[\"80\"],\"localPortNumber\":[\"$PORT\"]}"
