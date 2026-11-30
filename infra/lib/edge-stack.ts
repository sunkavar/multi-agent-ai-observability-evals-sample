import * as cdk from 'aws-cdk-lib';
import * as wafv2 from 'aws-cdk-lib/aws-wafv2';
import { Construct } from 'constructs';
import { EDGE_REGION } from './config';

export interface EdgeStackProps extends cdk.StackProps {
  envName: string;
}

/** The chat page's WAF web ACL. CloudFront web ACLs can only be created in us-east-1, whatever the app's Region. */
export class EdgeStack extends cdk.Stack {
  readonly webAcl: wafv2.CfnWebACL;

  constructor(scope: Construct, id: string, props: EdgeStackProps) {
    super(scope, id, props);
    if (this.region !== EDGE_REGION) throw new Error(`The Edge stack must be in ${EDGE_REGION} (got ${this.region})`);
    const envName = props.envName;
    const rateLimit = Number(this.node.tryGetContext('chatRateLimit') ?? 2000);
    if (!Number.isInteger(rateLimit) || rateLimit < 10) {
      throw new Error(`context chatRateLimit must be an integer of at least 10 (WAF minimum); got ${this.node.tryGetContext('chatRateLimit')}`);
    }
    const tooBusyBody = 'TooBusy';
    this.webAcl = new wafv2.CfnWebACL(this, 'WebAcl', {
      scope: 'CLOUDFRONT',
      defaultAction: { allow: {} },
      visibilityConfig: { cloudWatchMetricsEnabled: true, metricName: `vegaseats-${envName}-web`, sampledRequestsEnabled: true },
      customResponseBodies: {
        [tooBusyBody]: {
          contentType: 'APPLICATION_JSON',
          content: '{"error":"Lots of people are asking right now \u2014 try again in a minute."}',
        },
      },
      rules: [
        {
          // Per source IP in 5 minutes; venue Wi-Fi shares one IP, so raise it with -c chatRateLimit for a crowd.
          name: 'ChatApiRateLimit',
          priority: 0,
          action: { block: { customResponse: { responseCode: 429, customResponseBodyKey: tooBusyBody } } },
          statement: {
            rateBasedStatement: {
              limit: rateLimit,
              aggregateKeyType: 'IP',
              evaluationWindowSec: 300,
              scopeDownStatement: {
                byteMatchStatement: {
                  searchString: '/api/',
                  fieldToMatch: { uriPath: {} },
                  positionalConstraint: 'STARTS_WITH',
                  textTransformations: [{ priority: 0, type: 'NONE' }],
                },
              },
            },
          },
          visibilityConfig: { cloudWatchMetricsEnabled: true, metricName: 'ChatApiRateLimit', sampledRequestsEnabled: true },
        },
        {
          name: 'AWSManagedRulesAmazonIpReputationList',
          priority: 1,
          overrideAction: { none: {} },
          statement: { managedRuleGroupStatement: { vendorName: 'AWS', name: 'AWSManagedRulesAmazonIpReputationList' } },
          visibilityConfig: { cloudWatchMetricsEnabled: true, metricName: 'AWSManagedRulesAmazonIpReputationList', sampledRequestsEnabled: true },
        },
      ],
    });

  }
}
