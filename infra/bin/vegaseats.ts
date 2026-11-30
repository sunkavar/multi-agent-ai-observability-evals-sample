#!/usr/bin/env node
import * as cdk from 'aws-cdk-lib';
import { AgentsStack } from '../lib/agents-stack';
import { DataStack } from '../lib/data-stack';
import { DatabaseStack } from '../lib/database-stack';
import { EdgeStack } from '../lib/edge-stack';
import { NetworkStack } from '../lib/network-stack';
import { ServicesStack } from '../lib/services-stack';
import { TrafficStack } from '../lib/traffic-stack';
import { WebStack } from '../lib/web-stack';
import { EDGE_REGION, checkRegion } from '../lib/config';

const app = new cdk.App();
const envName: string = app.node.tryGetContext('envName') ?? 'dev';
const env = { account: process.env.CDK_DEFAULT_ACCOUNT, region: checkRegion(process.env.CDK_DEFAULT_REGION) };
const prefix = `VegasEats-${envName}`;

const network = new NetworkStack(app, `${prefix}-Network`, { env, envName });
const data = new DataStack(app, `${prefix}-Data`, { env, envName });
const database = new DatabaseStack(app, `${prefix}-Database`, { env, envName, vpc: network.vpc });
const services = new ServicesStack(app, `${prefix}-Services`, {
  env,
  envName,
  vpc: network.vpc,
  restaurantsTable: data.restaurantsTable,
  database,
});
// The web ACL lives in us-east-1; CDK passes its ARN to the Web stack through SSM (cross-Region references).
const edge = new EdgeStack(app, `${prefix}-Edge`, { env: { ...env, region: EDGE_REGION }, envName, crossRegionReferences: true });
const web = new WebStack(app, `${prefix}-Web`, { env, envName, webAclArn: edge.webAcl.attrArn, crossRegionReferences: true });
// The five agents, from agentcore/agentcore.json. Deployed last: the Menu agent reads the Web stack's signing key.
new AgentsStack(app, `${prefix}-Agents`, {
  env,
  envName,
  vpc: network.vpc,
  agentSecurityGroup: services.agentSecurityGroup,
  servicesUrl: services.servicesUrl,
}).addStackDependency(web);
// Background chat traffic every 5 minutes; opt in with -c trafficGenerator=true.
if (String(app.node.tryGetContext('trafficGenerator')) === 'true') {
  new TrafficStack(app, `${prefix}-Traffic`, { env, envName });
}

cdk.Tags.of(app).add('application', 'VegasEats');
cdk.Tags.of(app).add('environment', envName);
