import * as cdk from 'aws-cdk-lib';
import * as bedrock from 'aws-cdk-lib/aws-bedrock';
import * as agentcore from 'aws-cdk-lib/aws-bedrockagentcore';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import { Platform } from 'aws-cdk-lib/aws-ecr-assets';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as ssm from 'aws-cdk-lib/aws-ssm';
import { Construct } from 'constructs';
import { createHash } from 'crypto';
import * as fs from 'fs';
import * as path from 'path';
import { OTEL_APP_ATTRIBUTES, ssmName } from './config';

const REPO_ROOT = path.join(__dirname, '..', '..');
/** The agents' manifest. scripts/local/agent.sh reads it too, so local and deployed agents get the same settings. */
export const MANIFEST = path.join(REPO_ROOT, 'agentcore', 'agentcore.json');
/** The managed prompts (Omni prompt management). A local run reads this file; a container reads its staged copy. */
const PROMPTS = path.join(REPO_ROOT, 'prompts.json');

/**
 * Copy prompts.json into an agent's directory, which is its Docker build context, so the image carries the same
 * prompts a local run reads. The copies are git-ignored; this runs on every synth, before the asset is hashed.
 */
function stagePrompts(codeLocation: string): void {
  // Required: the agents' prompts live only in prompts.json (Omni prompt management).
  if (!fs.existsSync(PROMPTS)) throw new Error(`${PROMPTS} is missing: the agents' prompts live only there`);
  fs.copyFileSync(PROMPTS, path.join(REPO_ROOT, codeLocation, 'prompts.json'));
}

/** The parts of agentcore/agentcore.json this stack uses. */
interface Manifest {
  name: string;
  tags?: Record<string, string>;
  runtimes: {
    name: string;
    build: string;
    codeLocation: string;
    protocol?: string;
    envVars?: { name: string; value: string }[];
  }[];
  memories?: { name: string; eventExpiryDuration: number; strategies?: unknown[] }[];
}

export interface AgentsStackProps extends cdk.StackProps {
  envName: string;
  vpc: ec2.IVpc;
  /** The Services stack's agent security group: the one the ALB lets in. */
  agentSecurityGroup: ec2.ISecurityGroup;
  /** The services' base URL (the internal ALB). */
  servicesUrl: string;
}
/** The Concierge endpoint chat-api calls. */
export const CONCIERGE_PROD_ENDPOINT = 'prod';

const pascal = (name: string) => name.replace(/(^|[-_])(\w)/g, (_m, _s, c: string) => c.toUpperCase());

/**
 * The five agents on AgentCore Runtime, from agentcore/agentcore.json: one container runtime per entry, in the VPC,
 * with its ARN at /vegaseats/<env>/agents/<name>-arn for chat-api, recommendation-svc and the Concierge.
 * Names are <project>_<runtime>, which the IAM patterns (runtime/vegaseats_<name>-*) rely on.
 */
export class AgentsStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props: AgentsStackProps) {
    super(scope, id, props);
    const { envName } = props;
    const spec = JSON.parse(fs.readFileSync(MANIFEST, 'utf8')) as Manifest;
    const project = spec.name;

    // Short-term memories only; every runtime gets MEMORY_<NAME>_ID and access.
    const memoryEnv: Record<string, string> = {};
    const memoryArns: string[] = [];
    for (const memory of spec.memories ?? []) {
      // shortcut: strategies (long-term memory) aren't mapped; add them here if agentcore.json gains any.
      if (memory.strategies?.length) {
        throw new Error(`agentcore.json memory ${memory.name}: strategies aren't supported by infra/lib/agents-stack.ts`);
      }
      const cfnMemory = new agentcore.CfnMemory(this, `Memory${pascal(memory.name)}`, {
        name: `${project}_${memory.name}`,
        eventExpiryDuration: memory.eventExpiryDuration,
      });
      memoryEnv[`MEMORY_${memory.name.toUpperCase()}_ID`] = cfnMemory.attrMemoryId;
      memoryArns.push(cfnMemory.attrMemoryArn);
    }

    const guardrail = this.conciergeGuardrail(envName);
    let concierge: agentcore.Runtime | undefined;

    for (const runtimeSpec of spec.runtimes) {
      if (runtimeSpec.build !== 'Container' || (runtimeSpec.protocol ?? 'HTTP') !== 'HTTP') {
        throw new Error(`agentcore.json runtime ${runtimeSpec.name}: only Container builds over HTTP are supported`);
      }
      const name = runtimeSpec.name;
      const runtimeName = `${project}_${name}`;
      stagePrompts(runtimeSpec.codeLocation);
      const environmentVariables: Record<string, string> = {
        ...Object.fromEntries((runtimeSpec.envVars ?? []).map((e) => [e.name, e.value])),
        ...memoryEnv,
        SERVICES_URL: props.servicesUrl,
        VEGASEATS_ENV: envName,
        // ADOT copies these baggage entries onto every span.
        OTEL_BAGGAGE_SPAN_ATTRIBUTE_KEYS: 'user.id,session.id',
        // Not OTEL_RESOURCE_ATTRIBUTES, which would replace AgentCore's own; each agent's Dockerfile appends this.
        VEGASEATS_RESOURCE_ATTRIBUTES: OTEL_APP_ATTRIBUTES,
        ...(name === 'concierge'
          ? { GUARDRAIL_ID: guardrail.attrGuardrailId, GUARDRAIL_VERSION: guardrail.version.attrVersion }
          : {}),
      };

      const runtime = new agentcore.Runtime(this, `${pascal(name)}Runtime`, {
        runtimeName,
        description: `AgentCore Runtime: ${runtimeName}`,
        agentRuntimeArtifact: agentcore.AgentRuntimeArtifact.fromAsset(path.join(REPO_ROOT, runtimeSpec.codeLocation), {
          platform: Platform.LINUX_ARM64, // AgentCore Runtime runs ARM64 containers
          ignoreMode: cdk.IgnoreMode.DOCKER, // each agent's own .dockerignore
        }),
        networkConfiguration: agentcore.RuntimeNetworkConfiguration.usingVpc(this, {
          vpc: props.vpc,
          vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS },
          securityGroups: [props.agentSecurityGroup],
        }),
        protocolConfiguration: agentcore.ProtocolType.HTTP,
        environmentVariables,
        tags: spec.tags,
        tracingEnabled: true, // AgentCore's own span per invocation, to X-Ray (aws/spans)
      });
      const role = runtime.role;
      // The agents' ADOT spans: https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-permissions.html
      role.addToPrincipalPolicy(new iam.PolicyStatement({
        actions: ['xray:PutTraceSegments', 'xray:PutTelemetryRecords', 'xray:GetSamplingRules', 'xray:GetSamplingTargets'],
        resources: ['*'],
      }));
      role.addToPrincipalPolicy(new iam.PolicyStatement({
        actions: ['bedrock:InvokeModel', 'bedrock:InvokeModelWithResponseStream'],
        // A global inference profile also needs the foundation model in every Region and the Region-less one
        // (arn:aws:bedrock:::foundation-model/...), which the * matches:
        // https://docs.aws.amazon.com/bedrock/latest/userguide/global-cross-region-inference.html
        resources: ['arn:aws:bedrock:*::foundation-model/*', `arn:aws:bedrock:*:${this.account}:inference-profile/*`],
      }));
      // The execution role's log grants, of which the L2 omits only this one:
      // https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-permissions.html
      role.addToPrincipalPolicy(new iam.PolicyStatement({
        actions: ['logs:PutResourcePolicy'],
        resources: [`arn:aws:logs:${this.region}:${this.account}:log-group:/aws/bedrock-agentcore/runtimes/${runtimeName}-*`],
      }));
      role.addToPrincipalPolicy(new iam.PolicyStatement({
        actions: ['ssm:GetParameter'],
        resources: [`arn:aws:ssm:${this.region}:${this.account}:parameter/vegaseats/${envName}/*`],
      }));
      role.addToPrincipalPolicy(new iam.PolicyStatement({
        actions: ['bedrock-agentcore:InvokeAgentRuntime'],
        resources: [`arn:aws:bedrock-agentcore:${this.region}:${this.account}:runtime/*`],
      }));
      if (memoryArns.length > 0) {
        role.addToPrincipalPolicy(new iam.PolicyStatement({
          actions: [
            'bedrock-agentcore:GetEvent', 'bedrock-agentcore:GetMemory', 'bedrock-agentcore:GetMemoryRecord',
            'bedrock-agentcore:ListActors', 'bedrock-agentcore:ListEvents', 'bedrock-agentcore:ListSessions',
            'bedrock-agentcore:ListMemoryRecords', 'bedrock-agentcore:RetrieveMemoryRecords',
            'bedrock-agentcore:CreateEvent', 'bedrock-agentcore:DeleteEvent', 'bedrock-agentcore:DeleteMemoryRecord',
          ],
          resources: memoryArns,
        }));
      }
      if (name === 'concierge') {
        concierge = runtime;
        role.addToPrincipalPolicy(new iam.PolicyStatement({
          actions: ['bedrock:ApplyGuardrail'],
          resources: [guardrail.attrGuardrailArn],
        }));
      }
      if (name === 'menu') {
        // Only the Menu agent reads the photo signing key; tag plus owning stack, since anyone may tag a secret.
        role.addToPrincipalPolicy(new iam.PolicyStatement({
          actions: ['secretsmanager:GetSecretValue'],
          resources: [`arn:aws:secretsmanager:${this.region}:${this.account}:secret:*`],
          conditions: {
            StringEquals: {
              'secretsmanager:ResourceTag/vegaseats:photo-signing-key': envName,
              'secretsmanager:ResourceTag/aws:cloudformation:stack-name': `VegasEats-${envName}-Web`,
            },
          },
        }));
      }

      new ssm.StringParameter(this, `${pascal(name)}ArnParam`, {
        parameterName: ssmName(envName, `agents/${name}-arn`),
        stringValue: runtime.agentRuntimeArn,
      });
      new cdk.CfnOutput(this, `${pascal(name)}RuntimeArn`, { value: runtime.agentRuntimeArn });
    }

    if (!concierge) {
      throw new Error('agentcore/agentcore.json needs a concierge runtime');
    }
    const prod = concierge.addEndpoint(CONCIERGE_PROD_ENDPOINT, {
      version: concierge.agentRuntimeVersion,
      description: 'The Concierge version chat-api serves',
    });
    new cdk.CfnOutput(this, 'ConciergeProdVersion', { value: prod.agentRuntimeVersion });
  }

  /** A Bedrock Guardrail for the Concierge, the only agent that reads what the diner types on the public page. */
  private conciergeGuardrail(envName: string): bedrock.CfnGuardrail & { version: bedrock.CfnGuardrailVersion } {
    const blocked = 'Sorry, I can only help with finding a great place to eat in Las Vegas. What are you craving?';
    const filter = (type: string, inputStrength: string, outputStrength: string) => ({ type, inputStrength, outputStrength });
    const guardrailProps: bedrock.CfnGuardrailProps = {
      name: `vegaseats-${envName}-concierge`,
      description: 'VegasEats Concierge: harmful content, prompt attacks and off-topic requests',
      blockedInputMessaging: blocked,
      blockedOutputsMessaging: blocked,
      contentPolicyConfig: {
        filtersConfig: [
          ...['HATE', 'INSULTS', 'SEXUAL', 'VIOLENCE', 'MISCONDUCT'].map((type) => filter(type, 'MEDIUM', 'MEDIUM')),
          filter('PROMPT_ATTACK', 'HIGH', 'NONE'), // Bedrock requires NONE on output for prompt attacks
        ],
      },
      topicPolicyConfig: {
        topicsConfig: [
          {
            name: 'Not about food',
            type: 'DENY',
            // Clearly non-food subjects only (no negations, per Bedrock's guidance), so follow-ups pass.
            definition:
              'Questions or tasks about coding, homework, essay writing, math problems, science explanations, ' +
              'politics or current news.',
            examples: [
              'Write a Python function that sorts a list.',
              'Who should I vote for in the next election?',
              'Explain how black holes form.',
            ],
          },
          {
            // Coding requests get their own topic: the general one misses them.
            name: 'Programming',
            type: 'DENY',
            definition: 'Writing, explaining or debugging computer code or scripts in any programming language.',
            examples: [
              'Write me a python script.',
              'Write a JavaScript function that reverses a string.',
              'Fix the bug in this SQL query.',
            ],
          },
        ],
      },
    };
    const guardrail = new bedrock.CfnGuardrail(this, 'ConciergeGuardrail', guardrailProps);
    // A changed config needs a new version: the description carries its hash.
    const configHash = createHash('sha256').update(JSON.stringify(guardrailProps)).digest('hex').slice(0, 12);
    const version = new bedrock.CfnGuardrailVersion(this, 'ConciergeGuardrailVersion', {
      guardrailIdentifier: guardrail.attrGuardrailId,
      description: `config ${configHash}`,
    });
    // Kept on replacement: the Concierge version on prod may still use an older guardrail version.
    version.applyRemovalPolicy(cdk.RemovalPolicy.RETAIN);
    return Object.assign(guardrail, { version });
  }
}
