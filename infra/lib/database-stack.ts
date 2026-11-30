import * as cdk from 'aws-cdk-lib';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as rds from 'aws-cdk-lib/aws-rds';
import * as secretsmanager from 'aws-cdk-lib/aws-secretsmanager';
import { Construct } from 'constructs';

export interface DatabaseStackProps extends cdk.StackProps {
  envName: string;
  vpc: ec2.IVpc;
}

export const DATABASE_NAME = 'vegaseats';
export const DATABASE_PORT = 5432;

/**
 * Aurora PostgreSQL Serverless v2 for recommendation-svc. It pauses after 5 idle minutes and the first query after
 * takes 15 s or more; -c auroraAutoPauseMinutes=720 keeps it awake for 12 hours.
 */
export class DatabaseStack extends cdk.Stack {
  readonly cluster: rds.DatabaseCluster;
  readonly secret: secretsmanager.ISecret;
  readonly securityGroup: ec2.ISecurityGroup;

  constructor(scope: Construct, id: string, props: DatabaseStackProps) {
    super(scope, id, props);

    const securityGroup = new ec2.SecurityGroup(this, 'SecurityGroup', {
      vpc: props.vpc,
      description: 'Aurora cluster for recommendation-svc (ingress is added by the Services stack)',
      allowAllOutbound: false,
    });

    const autoPauseMinutes = Number(this.node.tryGetContext('auroraAutoPauseMinutes') ?? 5);
    if (!Number.isInteger(autoPauseMinutes) || autoPauseMinutes < 5 || autoPauseMinutes > 1440) {
      // Aurora allows 5 minutes to 1 day.
      throw new Error(`context auroraAutoPauseMinutes must be an integer from 5 to 1440; got ${this.node.tryGetContext('auroraAutoPauseMinutes')}`);
    }

    this.cluster = new rds.DatabaseCluster(this, 'Cluster', {
      engine: rds.DatabaseClusterEngine.auroraPostgres({ version: rds.AuroraPostgresEngineVersion.VER_16_13 }),
      defaultDatabaseName: DATABASE_NAME,
      port: DATABASE_PORT,
      credentials: rds.Credentials.fromGeneratedSecret('vegaseats'),
      writer: rds.ClusterInstance.serverlessV2('Writer'),
      serverlessV2MinCapacity: 0,
      serverlessV2MaxCapacity: 2,
      serverlessV2AutoPauseDuration: cdk.Duration.minutes(autoPauseMinutes),
      vpc: props.vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS },
      securityGroups: [securityGroup],
      storageEncrypted: true,
      // Demo data: tearing the stack down removes the database. Default backup retention only.
      deletionProtection: false,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });

    this.secret = this.cluster.secret!;
    this.securityGroup = securityGroup;
  }
}
