import * as cdk from 'aws-cdk-lib';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as scheduler from 'aws-cdk-lib/aws-scheduler';
import * as targets from 'aws-cdk-lib/aws-scheduler-targets';
import * as path from 'path';
import { Construct } from 'constructs';
import { ssmName } from './config';

export interface TrafficStackProps extends cdk.StackProps {
  envName: string;
}

/** Optional scheduled chats through the public endpoint, so the account always has recent traces. */
export class TrafficStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props: TrafficStackProps) {
    super(scope, id, props);

    const repoRoot = path.join(__dirname, '..', '..');
    const chatUrlParam = ssmName(props.envName, 'chat-url');
    const minutes = Number(this.node.tryGetContext('trafficEveryMinutes') ?? 5);
    if (!Number.isInteger(minutes) || minutes < 5 || minutes > 1440) {
      throw new Error(`context trafficEveryMinutes must be an integer from 5 to 1440; got ${this.node.tryGetContext('trafficEveryMinutes')}`);
    }
    const perRun = Number(this.node.tryGetContext('trafficConversations') ?? 1);
    if (!Number.isInteger(perRun) || perRun < 1 || perRun > 10) {
      throw new Error(`context trafficConversations must be an integer from 1 to 10; got ${this.node.tryGetContext('trafficConversations')}`);
    }

    const logGroup = new logs.LogGroup(this, 'TrafficGenLogs', {
      retention: logs.RetentionDays.ONE_WEEK,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });
    const fn = new lambda.Function(this, 'TrafficGen', {
      runtime: lambda.Runtime.PYTHON_3_12,
      architecture: lambda.Architecture.ARM_64,
      handler: 'handler.handler',
      code: lambda.Code.fromAsset(path.join(repoRoot, 'infra', 'lambda', 'traffic_gen')),
      // Conversations run in parallel; one has at most 3 turns of up to 60 s each plus a few seconds between them.
      timeout: cdk.Duration.minutes(5),
      memorySize: 256,
      reservedConcurrentExecutions: 1, // runs never overlap
      logGroup,
      environment: { CHAT_URL_PARAM: chatUrlParam, CONVERSATIONS_PER_RUN: String(perRun) },
    });
    fn.addToRolePolicy(new iam.PolicyStatement({
      actions: ['ssm:GetParameter'],
      resources: [`arn:aws:ssm:${this.region}:${this.account}:parameter${chatUrlParam}`],
    }));

    new scheduler.Schedule(this, 'TrafficSchedule', {
      description: `VegasEats ${props.envName}: background chat traffic`,
      schedule: scheduler.ScheduleExpression.rate(cdk.Duration.minutes(minutes)),
      target: new targets.LambdaInvoke(fn, { retryAttempts: 0 }), // a missed run is fine; the next one comes soon
    });
  }
}
