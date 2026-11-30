import * as cdk from 'aws-cdk-lib';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as s3deploy from 'aws-cdk-lib/aws-s3-deployment';
import * as secretsmanager from 'aws-cdk-lib/aws-secretsmanager';
import * as ssm from 'aws-cdk-lib/aws-ssm';
import * as cr from 'aws-cdk-lib/custom-resources';
import * as path from 'path';
import { Construct } from 'constructs';
import { execSync } from 'child_process';
import { ADOT_LAMBDA_NODE_LAYER, OTEL_APP_ATTRIBUTES, ssmName } from './config';

export interface WebStackProps extends cdk.StackProps {
  envName: string;
  /** The Edge stack's CloudFront web ACL (us-east-1). */
  webAclArn: string;
}

/** The QR-code target: a static chat page, /api/chat and /api/user (Lambda) and the dish photos (/images/*) behind one CloudFront distribution. */
export class WebStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props: WebStackProps) {
    super(scope, id, props);
    if (cdk.Token.isUnresolved(this.region)) {
      throw new Error('The Web stack needs an explicit Region (the ADOT layer depends on it): '
        + 'set AWS_REGION or CDK_DEFAULT_REGION before running cdk.');
    }
    const repoRoot = path.join(__dirname, '..', '..');

    const site = new s3.Bucket(this, 'Site', {
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      enforceSSL: true,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
      autoDeleteObjects: true,
    });

    // Dish photos get their own bucket: the site deployment prunes everything not in web/.
    const photos = new s3.Bucket(this, 'DishPhotos', {
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      enforceSSL: true,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
      autoDeleteObjects: true,
    });
    new ssm.StringParameter(this, 'DishPhotosBucketParam', {
      parameterName: ssmName(props.envName, 'dish-photos-bucket'),
      stringValue: photos.bucketName,
    });

    // Photos are served only with CloudFront signed URLs, so traces can show them while they stay private. The key
    // pair is generated in the account and the private key lives only in this secret (version stage r<rotation>).
    // A higher -c photoKeyRotation makes a new pair and revokes old URLs; a lower one fails the deploy.
    const rotation = String(this.node.tryGetContext('photoKeyRotation') ?? '1');
    // No leading zeros: the value is compared as a number and used as text.
    if (!/^[1-9][0-9]{0,3}$/.test(rotation)) {
      throw new Error('context photoKeyRotation must be a whole number from 1 to 9999, without leading zeros');
    }
    const signingSecret = new secretsmanager.Secret(this, 'PhotoSigningKey', {
      description: `VegasEats ${props.envName}: private key that signs the dish photo URLs (CloudFront signed URLs)`,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });
    // Scopes the Menu agent's and the GitHub deploy role's read permission.
    cdk.Tags.of(signingSecret).add('vegaseats:photo-signing-key', props.envName);
    const keyMaker = new lambda.Function(this, 'PhotoSigningKeyMaker', {
      runtime: lambda.Runtime.NODEJS_22_X,
      architecture: lambda.Architecture.ARM_64,
      handler: 'index.handler',
      code: lambda.Code.fromAsset(path.join(repoRoot, 'infra', 'lambda', 'photo_signing_key')),
      timeout: cdk.Duration.seconds(30),
      logGroup: new logs.LogGroup(this, 'PhotoSigningKeyMakerLogs', {
        retention: logs.RetentionDays.ONE_WEEK,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      }),
    });
    signingSecret.grantRead(keyMaker);
    // Only the writes the handler makes: a new key version, and moving the r<n> labels off old versions.
    keyMaker.addToRolePolicy(new iam.PolicyStatement({
      actions: ['secretsmanager:PutSecretValue', 'secretsmanager:UpdateSecretVersionStage'],
      resources: [signingSecret.secretArn],
    }));
    // To tell a rollback from a deploy that forgot -c photoKeyRotation.
    keyMaker.addToRolePolicy(new iam.PolicyStatement({ actions: ['cloudformation:DescribeStacks'], resources: [this.stackId] }));
    const signingKey = new cdk.CustomResource(this, 'PhotoSigningKeyPair', {
      serviceToken: new cr.Provider(this, 'PhotoSigningKeyProvider', {
        onEventHandler: keyMaker,
        logGroup: new logs.LogGroup(this, 'PhotoSigningKeyProviderLogs', {
          retention: logs.RetentionDays.ONE_WEEK,
          removalPolicy: cdk.RemovalPolicy.DESTROY,
        }),
      }).serviceToken,
      properties: { SecretArn: signingSecret.secretArn, Rotation: rotation },
    });
    const publicKey = new cloudfront.PublicKey(this, 'PhotoSigningPublicKey', {
      publicKeyName: `vegaseats-${props.envName}-photos-${rotation}`, // a new name per key: the key can't be changed in place
      encodedKey: signingKey.getAttString('PublicKey'),
      comment: `VegasEats ${props.envName}: signs the dish photo URLs`,
    });
    const photoKeys = new cloudfront.KeyGroup(this, 'PhotoKeyGroup', { items: [publicKey] });
    // Key pair ID and version stage in one value, so a reader never mixes two keys during a rotation.
    new ssm.StringParameter(this, 'PhotoSigningKeyParam', {
      parameterName: ssmName(props.envName, 'photo-signing-key'),
      stringValue: `${publicKey.publicKeyId} r${rotation}`,
    });
    new ssm.StringParameter(this, 'PhotoSigningSecretArnParam', {
      parameterName: ssmName(props.envName, 'photo-signing-secret-arn'),
      stringValue: signingSecret.secretArn,
    });

    const layerArn = ADOT_LAMBDA_NODE_LAYER[this.region];
    if (!layerArn) throw new Error(`No ADOT Lambda layer listed for ${this.region} in ADOT_LAMBDA_NODE_LAYER (infra/lib/config.ts)`);
    // Node.js because Lambda response streaming isn't available for Python.
    const chatApiDir = path.join(repoRoot, 'infra', 'lambda', 'chat_api');
    const install = 'npm ci --omit=dev --no-audit --no-fund';
    const chatApi = new lambda.Function(this, 'ChatApi', {
      runtime: lambda.Runtime.NODEJS_22_X,
      architecture: lambda.Architecture.ARM_64,
      handler: 'index.handler',
      code: lambda.Code.fromAsset(chatApiDir, {
        exclude: ['node_modules'],
        bundling: {
          image: lambda.Runtime.NODEJS_22_X.bundlingImage,
          command: ['bash', '-c', `cp index.js package.json package-lock.json /asset-output/ && cd /asset-output && HOME=/tmp ${install}`],
          local: {
            tryBundle(outputDir: string) {
              try {
                execSync(`cp index.js package.json package-lock.json "${outputDir}/" && cd "${outputDir}" && ${install}`,
                  { cwd: chatApiDir, stdio: 'inherit' });
                return true;
              } catch {
                return false; // no npm here: bundle in Docker instead
              }
            },
          },
        },
      }),
      timeout: cdk.Duration.seconds(60),
      memorySize: 256,
      // Caps concurrent chats (and Bedrock spend); needs an account Lambda concurrency limit of at least 150.
      reservedConcurrentExecutions: 50,
      tracing: lambda.Tracing.ACTIVE,
      layers: [lambda.LayerVersion.fromLayerVersionArn(this, 'AdotLayer', layerArn)],
      environment: {
        VEGASEATS_ENV: props.envName,
        AWS_LAMBDA_EXEC_WRAPPER: '/opt/otel-instrument', // the ADOT Node.js layer's wrapper; it traces streaming handlers too
        OTEL_AWS_APPLICATION_SIGNALS_ENABLED: 'false',
        OTEL_SERVICE_NAME: 'chat-api',
        OTEL_RESOURCE_ATTRIBUTES: OTEL_APP_ATTRIBUTES,
        // ADOT copies these baggage entries onto the spans that call the Concierge.
        OTEL_BAGGAGE_SPAN_ATTRIBUTE_KEYS: 'user.id,session.id',
      },
    });
    // One item counts the users handed out by POST /api/user, so each QR scan gets the next user-<n>.
    const userCounter = new dynamodb.Table(this, 'UserCounter', {
      partitionKey: { name: 'id', type: dynamodb.AttributeType.STRING },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });
    chatApi.addEnvironment('USER_COUNTER_TABLE', userCounter.tableName);
    chatApi.addToRolePolicy(new iam.PolicyStatement({ actions: ['dynamodb:UpdateItem'], resources: [userCounter.tableArn] }));
    chatApi.addToRolePolicy(new iam.PolicyStatement({
      actions: ['ssm:GetParameter'],
      resources: [`arn:aws:ssm:${this.region}:${this.account}:parameter${ssmName(props.envName, 'agents/concierge-arn')}`],
    }));
    chatApi.addToRolePolicy(new iam.PolicyStatement({
      actions: ['bedrock-agentcore:InvokeAgentRuntime'],
      // Only the Concierge and its endpoints (runtime IDs are the name plus a random suffix).
      resources: [`arn:aws:bedrock-agentcore:${this.region}:${this.account}:runtime/vegaseats_concierge-*`],
    }));
    const chatUrl = chatApi.addFunctionUrl({ authType: lambda.FunctionUrlAuthType.AWS_IAM, invokeMode: lambda.InvokeMode.RESPONSE_STREAM });

    const pageHeaders = new cloudfront.ResponseHeadersPolicy(this, 'PageHeaders', {
      securityHeadersBehavior: {
        contentSecurityPolicy: {
          override: true,
          contentSecurityPolicy:
            "default-src 'self'; connect-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; frame-ancestors 'none'",
        },
        strictTransportSecurity: { override: true, accessControlMaxAge: cdk.Duration.days(365), includeSubdomains: true },
        contentTypeOptions: { override: true },
        referrerPolicy: { override: true, referrerPolicy: cloudfront.HeadersReferrerPolicy.STRICT_ORIGIN_WHEN_CROSS_ORIGIN },
      },
    });

    // The page and /api are public: the WAF rate limit above and the chat Lambda's reserved concurrency cap the use.
    const distribution = new cloudfront.Distribution(this, 'Distribution', {
      webAclId: props.webAclArn,
      defaultRootObject: 'index.html',
      defaultBehavior: {
        origin: origins.S3BucketOrigin.withOriginAccessControl(site),
        viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
        responseHeadersPolicy: pageHeaders,
      },
      additionalBehaviors: {
        '/api/*': {
          origin: origins.FunctionUrlOrigin.withOriginAccessControl(chatUrl, { readTimeout: cdk.Duration.seconds(60) }),
          viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.HTTPS_ONLY,
          allowedMethods: cloudfront.AllowedMethods.ALLOW_ALL,
          cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
          originRequestPolicy: cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
        },
        // Signed URLs only: unsigned or expired requests get CloudFront's 403.
        '/images/*': {
          origin: origins.S3BucketOrigin.withOriginAccessControl(photos),
          viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
          cachePolicy: cloudfront.CachePolicy.CACHING_OPTIMIZED,
          responseHeadersPolicy: pageHeaders,
          trustedKeyGroups: [photoKeys],
        },
      },
    });

    new s3deploy.BucketDeployment(this, 'DeploySite', {
      sources: [s3deploy.Source.asset(path.join(repoRoot, 'web'))],
      destinationBucket: site,
      distribution,
    });

    // The photos and thumbnails from data/dish-images.zip, extracted under images/.
    new s3deploy.BucketDeployment(this, 'DeployDishPhotos', {
      sources: [s3deploy.Source.asset(path.join(repoRoot, 'data', 'dish-images.zip'))],
      destinationBucket: photos,
      destinationKeyPrefix: 'images/',
      prune: true,
      contentType: 'image/jpeg',
      cacheControl: [
        s3deploy.CacheControl.maxAge(cdk.Duration.minutes(5)),
        s3deploy.CacheControl.sMaxAge(cdk.Duration.days(1)),
      ],
      // The 4 MB zip is extracted and synced in the handler; the default 128 MB is too little.
      memoryLimit: 1024,
      distribution,
      distributionPaths: ['/images/*'],
    });

    const url = `https://${distribution.distributionDomainName}/`;
    new cdk.CfnOutput(this, 'ChatUrl', { value: url });
    new ssm.StringParameter(this, 'ChatUrlParam', { parameterName: ssmName(props.envName, 'chat-url'), stringValue: url });
  }
}
