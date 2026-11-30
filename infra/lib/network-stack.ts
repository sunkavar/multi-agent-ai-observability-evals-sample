import * as cdk from 'aws-cdk-lib';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as ssm from 'aws-cdk-lib/aws-ssm';
import * as cr from 'aws-cdk-lib/custom-resources';
import * as path from 'path';
import { Construct } from 'constructs';
import { ssmName } from './config';

// AZ IDs AgentCore Runtime VPC mode supports, commercial Regions:
// https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-vpc.html (Supported Availability Zones)
const AGENTCORE_ZONE_IDS: Record<string, string[]> = {
  'us-east-1': ['use1-az1', 'use1-az2', 'use1-az4'],
  'us-east-2': ['use2-az1', 'use2-az2', 'use2-az3'],
  'us-west-1': ['usw1-az1', 'usw1-az3'],
  'us-west-2': ['usw2-az1', 'usw2-az2', 'usw2-az3'],
  'ca-central-1': ['cac1-az1', 'cac1-az2', 'cac1-az4'],
  'sa-east-1': ['sae1-az1', 'sae1-az2', 'sae1-az3'],
  'eu-central-1': ['euc1-az1', 'euc1-az2', 'euc1-az3'],
  'eu-west-1': ['euw1-az1', 'euw1-az2', 'euw1-az3'],
  'eu-west-2': ['euw2-az1', 'euw2-az2', 'euw2-az3'],
  'eu-west-3': ['euw3-az1', 'euw3-az2', 'euw3-az3'],
  'eu-north-1': ['eun1-az1', 'eun1-az2', 'eun1-az3'],
  'eu-south-1': ['eus1-az1', 'eus1-az2', 'eus1-az3'],
  'eu-south-2': ['eus2-az1', 'eus2-az2', 'eus2-az3'],
  'ap-south-1': ['aps1-az1', 'aps1-az2', 'aps1-az3'],
  'ap-south-2': ['aps2-az1', 'aps2-az2', 'aps2-az3'],
  'ap-southeast-1': ['apse1-az1', 'apse1-az2', 'apse1-az3'],
  'ap-southeast-2': ['apse2-az1', 'apse2-az2', 'apse2-az3'],
  'ap-southeast-5': ['apse5-az1', 'apse5-az2', 'apse5-az3'],
  'ap-southeast-7': ['apse7-az1', 'apse7-az2', 'apse7-az3'],
  'ap-northeast-1': ['apne1-az1', 'apne1-az2', 'apne1-az4'],
  'ap-northeast-2': ['apne2-az1', 'apne2-az2', 'apne2-az3'],
};

export interface NetworkStackProps extends cdk.StackProps {
  envName: string;
}

/** One VPC (2 AgentCore-supported AZs, one NAT gateway to keep cost down) and CloudWatch Transaction Search. */
export class NetworkStack extends cdk.Stack {
  readonly vpc: ec2.IVpc;

  constructor(scope: Construct, id: string, props: NetworkStackProps) {
    super(scope, id, props);

    const setup = this.accountSetup();

    // AZ names map to different IDs in each account, so they're looked up at deploy time unless pinned.
    const azContext = this.node.tryGetContext('availabilityZones') as string | undefined;
    const pinned = azContext ? azContext.split(',').map((az) => az.trim()).filter(Boolean) : [];
    const azs = pinned.length > 0 ? pinned : this.agentCoreAvailabilityZones(setup);

    const vpc = new ec2.Vpc(this, 'Vpc', {
      availabilityZones: azs,
      natGateways: 1,
      subnetConfiguration: [
        { name: 'public', subnetType: ec2.SubnetType.PUBLIC, cidrMask: 24 },
        { name: 'private', subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS, cidrMask: 22 },
      ],
    });
    vpc.addGatewayEndpoint('DynamoDb', { service: ec2.GatewayVpcEndpointAwsService.DYNAMODB });
    vpc.addGatewayEndpoint('S3', { service: ec2.GatewayVpcEndpointAwsService.S3 });

    this.vpc = vpc;

    // Opt in with -c localTunnel=true (pass it on every later Network deploy, or the instance is removed).
    if (String(this.node.tryGetContext('localTunnel')) === 'true') {
      this.addLocalTunnel(vpc, props.envName);
    }
  }

  /** The two account-setup functions (infra/lambda/account_setup) and CloudWatch Transaction Search, which uses one. */
  private accountSetup(): { azs: lambda.Function } {
    const code = lambda.Code.fromAsset(path.join(__dirname, '..', 'lambda', 'account_setup'));
    const fn = (id: string, handler: string, statements: iam.PolicyStatement[]) => {
      const f = new lambda.Function(this, id, {
        runtime: lambda.Runtime.PYTHON_3_12,
        architecture: lambda.Architecture.ARM_64,
        handler,
        code,
        timeout: cdk.Duration.minutes(1),
        logGroup: new logs.LogGroup(this, `${id}Logs`, {
          retention: logs.RetentionDays.ONE_WEEK,
          removalPolicy: cdk.RemovalPolicy.DESTROY,
        }),
      });
      statements.forEach((s) => f.addToRolePolicy(s));
      return f;
    };
    // These actions have no resource-level permissions.
    const azs = fn('AvailabilityZonesFn', 'handler.availability_zones', [
      new iam.PolicyStatement({ actions: ['ec2:DescribeAvailabilityZones'], resources: ['*'] }),
    ]);
    const transactionSearch = fn('TransactionSearchFn', 'handler.transaction_search', [
      new iam.PolicyStatement({ actions: ['logs:DescribeResourcePolicies', 'logs:PutResourcePolicy'], resources: ['*'] }),
      new iam.PolicyStatement({
        actions: ['xray:GetTraceSegmentDestination', 'xray:UpdateTraceSegmentDestination'],
        resources: ['*'],
      }),
      // Switching the destination to CloudWatch Logs also starts Application Signals discovery.
      new iam.PolicyStatement({ actions: ['application-signals:StartDiscovery'], resources: ['*'] }),
      new iam.PolicyStatement({
        actions: ['iam:CreateServiceLinkedRole'],
        resources: [`arn:${cdk.Aws.PARTITION}:iam::${cdk.Aws.ACCOUNT_ID}:role/aws-service-role/application-signals.cloudwatch.amazonaws.com/*`],
        conditions: { StringEquals: { 'iam:AWSServiceName': 'application-signals.cloudwatch.amazonaws.com' } },
      }),
    ]);
    // Account-wide and idempotent; deleting the stack leaves it on.
    new cdk.CustomResource(this, 'TransactionSearch', {
      serviceToken: new cr.Provider(this, 'TransactionSearchProvider', { onEventHandler: transactionSearch }).serviceToken,
      properties: { Region: this.region, Account: this.account, Version: '1' },
    });
    return { azs };
  }

  /** This account's names for the first two AgentCore-supported AZ IDs, from a custom resource. */
  private agentCoreAvailabilityZones(setup: { azs: lambda.Function }): string[] {
    if (cdk.Token.isUnresolved(this.region)) {
      throw new Error('The Network stack needs an explicit Region (AWS_REGION or CDK_DEFAULT_REGION) to pick AgentCore AZs');
    }
    const zoneIds = AGENTCORE_ZONE_IDS[this.region];
    if (!zoneIds) {
      throw new Error(`AgentCore Runtime VPC mode lists no AZ IDs for ${this.region} (infra/lib/network-stack.ts, `
        + `AGENTCORE_ZONE_IDS: ${Object.keys(AGENTCORE_ZONE_IDS).join(', ')}); pass -c availabilityZones=<az>,<az> to pin them`);
    }
    const lookup = new cdk.CustomResource(this, 'AgentCoreAvailabilityZones', {
      serviceToken: new cr.Provider(this, 'AvailabilityZonesProvider', { onEventHandler: setup.azs }).serviceToken,
      properties: { ZoneIds: zoneIds, Count: '2' },
    });
    return [lookup.getAttString('Zone1'), lookup.getAttString('Zone2')];
  }

  /**
   * The instance `scripts/run-cloud.sh` port-forwards through to the internal ALB. No inbound rules, key pair or public
   * IP: only an SSM session gets in. Outbound only HTTPS and port 80 inside the VPC.
   */
  private addLocalTunnel(vpc: ec2.Vpc, envName: string): void {
    const securityGroup = new ec2.SecurityGroup(this, 'LocalTunnelSecurityGroup', {
      vpc,
      description: 'Local tunnel instance: no inbound; outbound HTTPS (SSM) and HTTP to the VPC (ALB)',
      allowAllOutbound: false,
    });
    securityGroup.addEgressRule(ec2.Peer.anyIpv4(), ec2.Port.tcp(443), 'SSM endpoints through the NAT gateway');
    securityGroup.addEgressRule(ec2.Peer.ipv4(vpc.vpcCidrBlock), ec2.Port.tcp(80), 'The services ALB');

    // Swap and a fast SSM agent restart keep the tunnel up under memory pressure. Changes replace the instance.
    const userData = ec2.UserData.forLinux();
    userData.addCommands(
      'dd if=/dev/zero of=/swapfile bs=1M count=1024 && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile',
      "echo '/swapfile none swap sw 0 0' >> /etc/fstab",
      'mkdir -p /etc/systemd/system/amazon-ssm-agent.service.d',
      "printf '[Service]\\nRestart=always\\nRestartSec=10\\n' > /etc/systemd/system/amazon-ssm-agent.service.d/restart.conf",
      'systemctl daemon-reload && systemctl restart amazon-ssm-agent',
    );

    const instance = new ec2.Instance(this, 'LocalTunnel', {
      vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS },
      // Not nano: account-wide SSM jobs exhaust 512 MB and take the SSM agent down.
      instanceType: ec2.InstanceType.of(ec2.InstanceClass.T4G, ec2.InstanceSize.SMALL),
      machineImage: ec2.MachineImage.latestAmazonLinux2023({ cpuType: ec2.AmazonLinuxCpuType.ARM_64 }),
      securityGroup,
      ssmSessionPermissions: true, // AmazonSSMManagedInstanceCore, so the SSM agent can register
      requireImdsv2: true,
      userData,
      userDataCausesReplacement: true,
      blockDevices: [{ deviceName: '/dev/xvda', volume: ec2.BlockDeviceVolume.ebs(8, { encrypted: true }) }],
    });
    cdk.Tags.of(instance).add('Name', `vegaseats-${envName}-local-tunnel`);

    new ssm.StringParameter(this, 'LocalTunnelInstanceId', {
      parameterName: ssmName(envName, 'local-tunnel-instance-id'),
      stringValue: instance.instanceId,
    });
  }
}
