import * as cdk from 'aws-cdk-lib';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import { Platform } from 'aws-cdk-lib/aws-ecr-assets';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as elbv2 from 'aws-cdk-lib/aws-elasticloadbalancingv2';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as logs from 'aws-cdk-lib/aws-logs';
import { IgnoreMode } from 'aws-cdk-lib';
import * as path from 'path';
import { Construct } from 'constructs';
import { ADOT_JAVA_INIT_IMAGE, ADOT_NODE_INIT_IMAGE, ADOT_PYTHON_INIT_IMAGE, CLOUDWATCH_AGENT_IMAGE, OTEL_APP_ATTRIBUTES } from '../config';

const REPO_ROOT = path.join(__dirname, '..', '..', '..');
// Build output and caches that must stay out of the image build context (same list as .dockerignore).
const BUILD_JUNK = [
  'services/**/__pycache__',
  'services/**/node_modules',
  'services/**/.venv',
  'services/**/target',
  'services/**/build',
];

export type Runtime = 'python' | 'java' | 'node';

/** How each language loads the ADOT SDK that the init container copies into a shared volume. */
interface RuntimeProfile {
  initImage: string;
  /** Run by the init container; copies the SDK into the shared volume. */
  copyCommand: (path: string) => string[];
  volume: string;
  path: string;
  /** Environment that makes the app load the SDK, plus any per-runtime settings. */
  loaderEnv: (path: string, healthCheckPath: string) => Record<string, string>;
  defaultCpu: number;
  defaultMemoryMiB: number;
}

const PROFILES: Record<Runtime, RuntimeProfile> = {
  python: {
    initImage: ADOT_PYTHON_INIT_IMAGE,
    copyCommand: (path) => ['cp', '-a', '/autoinstrumentation/.', path],
    volume: 'opentelemetry-auto-instrumentation-python',
    path: '/otel-auto-instrumentation-python',
    loaderEnv: (path, healthCheckPath) => ({
      PYTHONPATH: `${path}/opentelemetry/instrumentation/auto_instrumentation:${path}`,
      OTEL_PYTHON_DISTRO: 'aws_distro',
      OTEL_PYTHON_CONFIGURATOR: 'aws_configurator',
      // Keep ALB health checks out of the traces.
      OTEL_PYTHON_EXCLUDED_URLS: healthCheckPath,
    }),
    defaultCpu: 512,
    defaultMemoryMiB: 1024,
  },
  java: {
    initImage: ADOT_JAVA_INIT_IMAGE,
    copyCommand: (path) => ['cp', '-a', '/javaagent.jar', `${path}/javaagent.jar`],
    volume: 'opentelemetry-auto-instrumentation-java',
    path: '/otel-auto-instrumentation-java',
    // The ADOT Java agent can't exclude URLs, so health checks produce spans. The leading space is deliberate.
    loaderEnv: (path) => ({ JAVA_TOOL_OPTIONS: ` -javaagent:${path}/javaagent.jar` }),
    defaultCpu: 1024,
    defaultMemoryMiB: 2048,
  },
  node: {
    initImage: ADOT_NODE_INIT_IMAGE,
    copyCommand: (path) => ['cp', '-a', '/autoinstrumentation/.', path],
    volume: 'opentelemetry-auto-instrumentation-node',
    path: '/otel-auto-instrumentation-node',
    // ADOT Node only skips a hard-coded /ping path, so ALB health checks produce spans.
    loaderEnv: (path) => ({ NODE_OPTIONS: `--require ${path}/autoinstrumentation.js` }),
    defaultCpu: 512,
    defaultMemoryMiB: 1024,
  },
};

export interface InstrumentedServiceProps {
  runtime: Runtime;
  /** Container port the app listens on. Default 8080. */
  containerPort?: number;
  /** Task CPU units. Default depends on the runtime (512, or 1024 for Java). */
  cpu?: number;
  /** Task memory in MiB. Default depends on the runtime (1024, or 2048 for Java). */
  memoryLimitMiB?: number;
  /** Repo-relative paths, besides the service's own directory, that go into the image build context. */
  sharedInputs?: string[];
  /** Time ECS ignores failing load balancer health checks after a task starts (slow starters such as Java). */
  healthCheckGracePeriod?: cdk.Duration;
  cluster: ecs.ICluster;
  listener: elbv2.ApplicationListener;
  envName: string;
  /** Also used as OTEL_SERVICE_NAME, e.g. 'restaurant-svc'. */
  serviceName: string;
  /** Dockerfile path relative to the repo root; the build context is the repo root. */
  dockerfile: string;
  /** ALB path pattern(s), e.g. '/restaurants*' (an ALB rule takes up to 5). */
  pathPattern: string | string[];
  healthCheckPath: string;
  /** Unique ALB listener rule priority. */
  priority: number;
  environment?: Record<string, string>;
  /** Secrets Manager / SSM values that ECS injects as environment variables (the execution role gets read access). */
  secrets?: Record<string, ecs.Secret>;
}

/**
 * A Python, Java or Node service on Fargate (ARM64) with ADOT: an init container copies the SDK into a shared volume,
 * the app loads it, and a CloudWatch agent sidecar receives OTLP on localhost:4318.
 */
export class InstrumentedService extends Construct {
  readonly service: ecs.FargateService;
  readonly taskRole: iam.IRole;

  constructor(scope: Construct, id: string, props: InstrumentedServiceProps) {
    super(scope, id);
    const profile = PROFILES[props.runtime];
    const containerPort = props.containerPort ?? 8080;
    const serviceDir = path.posix.dirname(props.dockerfile);
    const region = cdk.Stack.of(this).region;

    const appLogs = new logs.LogGroup(this, 'AppLogs', {
      logGroupName: `/ecs/vegaseats-${props.envName}/${props.serviceName}`,
      retention: logs.RetentionDays.ONE_WEEK,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });
    const collectorLogs = new logs.LogGroup(this, 'CollectorLogs', {
      logGroupName: `/ecs/vegaseats-${props.envName}/${props.serviceName}-collector`,
      retention: logs.RetentionDays.ONE_WEEK,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });

    const task = new ecs.FargateTaskDefinition(this, 'Task', {
      cpu: props.cpu ?? profile.defaultCpu,
      memoryLimitMiB: props.memoryLimitMiB ?? profile.defaultMemoryMiB,
      runtimePlatform: {
        cpuArchitecture: ecs.CpuArchitecture.ARM64,
        operatingSystemFamily: ecs.OperatingSystemFamily.LINUX,
      },
      volumes: [{ name: profile.volume }],
    });

    const init = task.addContainer('init', {
      image: ecs.ContainerImage.fromRegistry(profile.initImage),
      essential: false,
      cpu: 32,
      memoryReservationMiB: 64,
      command: profile.copyCommand(profile.path),
      logging: ecs.LogDrivers.awsLogs({ streamPrefix: 'init', logGroup: appLogs }),
    });
    init.addMountPoints({ sourceVolume: profile.volume, containerPath: profile.path, readOnly: false });

    const app = task.addContainer('app', {
      image: ecs.ContainerImage.fromAsset(REPO_ROOT, {
        file: props.dockerfile,
        platform: Platform.LINUX_ARM64,
        ignoreMode: IgnoreMode.DOCKER,
        // Hash only this service's inputs; the junk is excluded again after the re-includes, since later patterns win.
        exclude: ['*', `!${serviceDir}`, ...(props.sharedInputs ?? []).map((p) => `!${p}`), ...BUILD_JUNK],
      }),
      essential: true,
      portMappings: [{ containerPort }],
      logging: ecs.LogDrivers.awsLogs({ streamPrefix: 'app', logGroup: appLogs }),
      secrets: props.secrets,
      environment: {
        ...props.environment,
        AWS_REGION: region,
        AWS_DEFAULT_REGION: region,
        ...profile.loaderEnv(profile.path, props.healthCheckPath),
        OTEL_PROPAGATORS: 'tracecontext,baggage,xray',
        OTEL_SERVICE_NAME: props.serviceName,
        OTEL_RESOURCE_ATTRIBUTES: OTEL_APP_ATTRIBUTES,
        OTEL_EXPORTER_OTLP_ENDPOINT: 'http://localhost:4318',
        OTEL_EXPORTER_OTLP_PROTOCOL: 'http/protobuf',
      },
    });
    app.addMountPoints({ sourceVolume: profile.volume, containerPath: profile.path, readOnly: false });
    app.addContainerDependencies({ container: init, condition: ecs.ContainerDependencyCondition.SUCCESS });

    // Added last so the app stays the task's default container (the load balancer target).
    task.addContainer('cloudwatch-agent', {
      image: ecs.ContainerImage.fromRegistry(CLOUDWATCH_AGENT_IMAGE),
      essential: false,
      cpu: 64,
      memoryReservationMiB: 128,
      environment: {
        CW_CONFIG_CONTENT: JSON.stringify({
          agent: { region },
          opentelemetry: { collect: { otlp: { grpc_endpoint: '0.0.0.0:4317', http_endpoint: '0.0.0.0:4318' } } },
        }),
      },
      logging: ecs.LogDrivers.awsLogs({ streamPrefix: 'cwagent', logGroup: collectorLogs }),
    });
    task.taskRole.addManagedPolicy(iam.ManagedPolicy.fromAwsManagedPolicyName('CloudWatchAgentServerPolicy'));

    this.service = new ecs.FargateService(this, 'Service', {
      cluster: props.cluster,
      taskDefinition: task,
      serviceName: props.serviceName,
      desiredCount: 1,
      minHealthyPercent: 100,
      circuitBreaker: { rollback: true },
      healthCheckGracePeriod: props.healthCheckGracePeriod,
      vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS },
    });

    props.listener.addTargets(`${id}Targets`, {
      priority: props.priority,
      conditions: [elbv2.ListenerCondition.pathPatterns([props.pathPattern].flat())],
      port: containerPort,
      protocol: elbv2.ApplicationProtocol.HTTP,
      targets: [this.service],
      healthCheck: { path: props.healthCheckPath, healthyHttpCodes: '200' },
      deregistrationDelay: cdk.Duration.seconds(10),
    });

    this.taskRole = task.taskRole;
  }
}
