import * as cdk from 'aws-cdk-lib';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as elbv2 from 'aws-cdk-lib/aws-elasticloadbalancingv2';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as ssm from 'aws-cdk-lib/aws-ssm';
import { Construct } from 'constructs';
import { PROBE_IMAGE, ssmName } from './config';
import { InstrumentedService } from './constructs/instrumented-service';
import { DATABASE_NAME, DATABASE_PORT, DatabaseStack } from './database-stack';

export interface ServicesStackProps extends cdk.StackProps {
  envName: string;
  vpc: ec2.IVpc;
  restaurantsTable: dynamodb.ITable;
  database: DatabaseStack;
}

/** ECS cluster, one internal ALB with path routing, and the microservices behind it. */
export class ServicesStack extends cdk.Stack {
  readonly cluster: ecs.Cluster;
  readonly listener: elbv2.ApplicationListener;
  readonly servicesUrl: string;
  /** The group the agent runtimes run in (the Agents stack): it may call the ALB. */
  readonly agentSecurityGroup: ec2.ISecurityGroup;

  constructor(scope: Construct, id: string, props: ServicesStackProps) {
    super(scope, id, props);

    this.cluster = new ecs.Cluster(this, 'Cluster', { vpc: props.vpc, clusterName: `vegaseats-${props.envName}` });

    const alb = new elbv2.ApplicationLoadBalancer(this, 'Alb', {
      vpc: props.vpc,
      internetFacing: false,
      vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS },
    });
    // Only callers inside the VPC (agents, probe tasks) can reach the services.
    alb.connections.allowFrom(ec2.Peer.ipv4(props.vpc.vpcCidrBlock), ec2.Port.tcp(80), 'VPC callers');
    // Agent runtimes (AgentCore, VPC mode) run in this group; it may call the ALB and nothing may call it.
    const agentSecurityGroup = new ec2.SecurityGroup(this, 'AgentSecurityGroup', {
      vpc: props.vpc,
      description: 'AgentCore agent runtimes (outbound only)',
      allowAllOutbound: true,
    });
    alb.connections.allowFrom(agentSecurityGroup, ec2.Port.tcp(80), 'Agent runtimes');
    this.agentSecurityGroup = agentSecurityGroup;
    this.listener = alb.addListener('Http', {
      port: 80,
      open: false,
      defaultAction: elbv2.ListenerAction.fixedResponse(404, {
        contentType: 'application/json',
        messageBody: '{"error":"not found"}',
      }),
    });
    this.servicesUrl = `http://${alb.loadBalancerDnsName}`;

    const restaurants = new InstrumentedService(this, 'RestaurantSvc', {
      runtime: 'python',
      sharedInputs: ['data/landmarks.json'],
      cluster: this.cluster,
      listener: this.listener,
      envName: props.envName,
      serviceName: 'restaurant-svc',
      dockerfile: 'services/restaurant-svc/Dockerfile',
      pathPattern: '/restaurants*',
      healthCheckPath: '/restaurants/health',
      priority: 10,
      environment: { TABLE_NAME: props.restaurantsTable.tableName },
    });
    props.restaurantsTable.grantReadData(restaurants.taskRole);

    const hoursSvc = new InstrumentedService(this, 'HoursSvc', {
      runtime: 'python',
      cluster: this.cluster,
      listener: this.listener,
      envName: props.envName,
      serviceName: 'hours-svc',
      dockerfile: 'services/hours-svc/Dockerfile',
      pathPattern: '/hours*',
      healthCheckPath: '/hours/health',
      priority: 20,
      environment: { TABLE_NAME: props.restaurantsTable.tableName },
    });
    props.restaurantsTable.grantReadData(hoursSvc.taskRole);

    const pricingSvc = new InstrumentedService(this, 'PricingSvc', {
      runtime: 'java',
      cluster: this.cluster,
      listener: this.listener,
      envName: props.envName,
      serviceName: 'pricing-svc',
      dockerfile: 'services/pricing-svc/Dockerfile',
      pathPattern: '/prices*',
      healthCheckPath: '/prices/health',
      priority: 30,
      healthCheckGracePeriod: cdk.Duration.seconds(90),
      environment: { TABLE_NAME: props.restaurantsTable.tableName },
    });
    props.restaurantsTable.grantReadData(pricingSvc.taskRole);

    // The database credentials reach the container as ECS secrets; only the execution role reads the secret.
    const dbSecret = props.database.secret;
    const recommendationSvc = new InstrumentedService(this, 'RecommendationSvc', {
      runtime: 'node',
      cluster: this.cluster,
      listener: this.listener,
      envName: props.envName,
      serviceName: 'recommendation-svc',
      dockerfile: 'services/recommendation-svc/Dockerfile',
      pathPattern: ['/picks*', '/recommendations*'],
      healthCheckPath: '/picks/health',
      priority: 40,
      environment: { DB_NAME: DATABASE_NAME, DB_PORT: String(DATABASE_PORT), DB_SSL: 'true', VEGASEATS_ENV: props.envName },
      secrets: {
        DB_HOST: ecs.Secret.fromSecretsManager(dbSecret, 'host'),
        DB_USER: ecs.Secret.fromSecretsManager(dbSecret, 'username'),
        DB_PASSWORD: ecs.Secret.fromSecretsManager(dbSecret, 'password'),
      },
    });
    // The Recommender's ARN is read from SSM at request time, so this stack doesn't depend on the Agents stack.
    recommendationSvc.taskRole.addToPrincipalPolicy(new iam.PolicyStatement({
      actions: ['ssm:GetParameter'],
      resources: [`arn:aws:ssm:${this.region}:${this.account}:parameter${ssmName(props.envName, 'agents/recommender-arn')}`],
    }));
    recommendationSvc.taskRole.addToPrincipalPolicy(new iam.PolicyStatement({
      actions: ['bedrock-agentcore:InvokeAgentRuntime'],
      // Only the Recommender (runtime IDs are the name plus a random suffix).
      resources: [`arn:aws:bedrock-agentcore:${this.region}:${this.account}:runtime/vegaseats_recommender-*`],
    }));
    // Only recommendation-svc reaches the database; the rule lives here so the Database stack doesn't depend on this.
    new ec2.CfnSecurityGroupIngress(this, 'DatabaseFromRecommendationSvc', {
      groupId: props.database.securityGroup.securityGroupId,
      sourceSecurityGroupId: recommendationSvc.service.connections.securityGroups[0].securityGroupId,
      ipProtocol: 'tcp',
      fromPort: DATABASE_PORT,
      toPort: DATABASE_PORT,
      description: 'recommendation-svc to Aurora',
    });

    // One-off probe task: scripts/probe.sh runs curl from inside the VPC to check the ALB routes.
    const probeLogs = new logs.LogGroup(this, 'ProbeLogs', {
      logGroupName: `/ecs/vegaseats-${props.envName}/probe`,
      retention: logs.RetentionDays.ONE_DAY,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });
    const probe = new ecs.FargateTaskDefinition(this, 'ProbeTask', {
      family: `vegaseats-${props.envName}-probe`,
      cpu: 256,
      memoryLimitMiB: 512,
      runtimePlatform: { cpuArchitecture: ecs.CpuArchitecture.ARM64, operatingSystemFamily: ecs.OperatingSystemFamily.LINUX },
    });
    probe.addContainer('curl', {
      image: ecs.ContainerImage.fromRegistry(PROBE_IMAGE),
      logging: ecs.LogDrivers.awsLogs({ streamPrefix: 'probe', logGroup: probeLogs }),
    });
    const probeSecurityGroup = new ec2.SecurityGroup(this, 'ProbeSecurityGroup', {
      vpc: props.vpc,
      description: 'scripts/probe.sh tasks (outbound only)',
      allowAllOutbound: true,
    });

    new ssm.StringParameter(this, 'ServicesUrl', {
      parameterName: ssmName(props.envName, 'services-url'),
      stringValue: this.servicesUrl,
    });
    new ssm.StringParameter(this, 'VpcId', {
      parameterName: ssmName(props.envName, 'vpc-id'),
      stringValue: props.vpc.vpcId,
    });
    new ssm.StringParameter(this, 'PrivateSubnetIds', {
      parameterName: ssmName(props.envName, 'private-subnet-ids'),
      stringValue: props.vpc.privateSubnets.map((s) => s.subnetId).join(','),
    });
    new ssm.StringParameter(this, 'AgentSecurityGroupId', {
      parameterName: ssmName(props.envName, 'agent-security-group-id'),
      stringValue: agentSecurityGroup.securityGroupId,
    });
    new cdk.CfnOutput(this, 'ProbeSubnets', {
      value: props.vpc.privateSubnets.map((s) => s.subnetId).join(','),
    });
    new cdk.CfnOutput(this, 'ProbeSecurityGroupId', { value: probeSecurityGroup.securityGroupId });
  }
}
