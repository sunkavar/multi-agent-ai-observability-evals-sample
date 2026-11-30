// Pinned images. The CloudWatch agent needs 1.300070 or later for its OTLP listener.
export const ADOT_PYTHON_INIT_IMAGE =
  'public.ecr.aws/aws-observability/adot-autoinstrumentation-python:v0.21.0';
export const ADOT_JAVA_INIT_IMAGE =
  'public.ecr.aws/aws-observability/adot-autoinstrumentation-java:v2.31.0';
export const ADOT_NODE_INIT_IMAGE =
  'public.ecr.aws/aws-observability/adot-autoinstrumentation-node:v0.13.0';
export const CLOUDWATCH_AGENT_IMAGE =
  'public.ecr.aws/cloudwatch-agent/cloudwatch-agent:1.300073.2b1889';
// Amazon Linux 2023 ships curl; used by scripts/probe.sh to call the internal ALB.
export const PROBE_IMAGE = 'public.ecr.aws/amazonlinux/amazonlinux:2023';

/** SSM parameter name for a VegasEats value, e.g. /vegaseats/dev/restaurants-table. */
export function ssmName(envName: string, key: string): string {
  return `/vegaseats/${envName}/${key}`;
}

// Resource attributes for every component, so they group as one application.
export const OTEL_APP_ATTRIBUTES = 'service.namespace=vegaseats,deployment.environment=vegaseats,deployment.environment.name=vegaseats';

// Regions with both AgentCore Runtime and Memory (the Concierge uses Memory), commercial partition only:
// https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-regions.html
export const SUPPORTED_REGIONS = [
  'us-east-1', 'us-east-2', 'us-west-2', 'ca-central-1', 'sa-east-1',
  'eu-central-1', 'eu-west-1', 'eu-west-2', 'eu-west-3', 'eu-north-1',
  'ap-south-1', 'ap-southeast-1', 'ap-southeast-2', 'ap-northeast-1', 'ap-northeast-2',
];

/** Throws unless `region` is a concrete Region VegasEats supports. */
export function checkRegion(region: string | undefined): string {
  if (!region || !SUPPORTED_REGIONS.includes(region)) {
    throw new Error(`VegasEats needs a Region with AgentCore Runtime and Memory: set AWS_REGION or CDK_DEFAULT_REGION `
      + `to one of ${SUPPORTED_REGIONS.join(', ')} (got ${region ?? 'none'}).`);
  }
  return region;
}

// CloudFront web ACLs (scope CLOUDFRONT) can only be created in us-east-1.
export const EDGE_REGION = 'us-east-1';

// ADOT Node.js Lambda layer for chat-api; version 16 or later traces response-streaming handlers. Current versions:
// https://github.com/aws-otel/aws-otel.github.io/blob/main/src/config/lambdaLayerArns.js
// 615299751070 is the AWS account that publishes the public ADOT layers.
export const ADOT_LAMBDA_NODE_LAYER: Record<string, string> = {
  'us-east-1': 'arn:aws:lambda:us-east-1:615299751070:layer:AWSOpenTelemetryDistroJs:16',
  'us-east-2': 'arn:aws:lambda:us-east-2:615299751070:layer:AWSOpenTelemetryDistroJs:16',
  'us-west-2': 'arn:aws:lambda:us-west-2:615299751070:layer:AWSOpenTelemetryDistroJs:16',
  'ca-central-1': 'arn:aws:lambda:ca-central-1:615299751070:layer:AWSOpenTelemetryDistroJs:16',
  'sa-east-1': 'arn:aws:lambda:sa-east-1:615299751070:layer:AWSOpenTelemetryDistroJs:16',
  'eu-central-1': 'arn:aws:lambda:eu-central-1:615299751070:layer:AWSOpenTelemetryDistroJs:16',
  'eu-west-1': 'arn:aws:lambda:eu-west-1:615299751070:layer:AWSOpenTelemetryDistroJs:16',
  'eu-west-2': 'arn:aws:lambda:eu-west-2:615299751070:layer:AWSOpenTelemetryDistroJs:16',
  'eu-west-3': 'arn:aws:lambda:eu-west-3:615299751070:layer:AWSOpenTelemetryDistroJs:16',
  'eu-north-1': 'arn:aws:lambda:eu-north-1:615299751070:layer:AWSOpenTelemetryDistroJs:16',
  'ap-south-1': 'arn:aws:lambda:ap-south-1:615299751070:layer:AWSOpenTelemetryDistroJs:16',
  'ap-southeast-1': 'arn:aws:lambda:ap-southeast-1:615299751070:layer:AWSOpenTelemetryDistroJs:16',
  'ap-southeast-2': 'arn:aws:lambda:ap-southeast-2:615299751070:layer:AWSOpenTelemetryDistroJs:16',
  'ap-northeast-1': 'arn:aws:lambda:ap-northeast-1:615299751070:layer:AWSOpenTelemetryDistroJs:16',
  'ap-northeast-2': 'arn:aws:lambda:ap-northeast-2:615299751070:layer:AWSOpenTelemetryDistroJs:16',
};
