import * as cdk from 'aws-cdk-lib';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as ssm from 'aws-cdk-lib/aws-ssm';
import * as triggers from 'aws-cdk-lib/triggers';
import * as fs from 'fs';
import * as path from 'path';
import { Construct } from 'constructs';
import { ssmName } from './config';

export interface DataStackProps extends cdk.StackProps {
  envName: string;
}

/** The restaurant snapshot table, seeded from data/restaurants.json and data/menus.json on deploy. */
export class DataStack extends cdk.Stack {
  readonly restaurantsTable: dynamodb.ITable;

  constructor(scope: Construct, id: string, props: DataStackProps) {
    super(scope, id, props);

    const table = new dynamodb.Table(this, 'Restaurants', {
      tableName: `vegaseats-${props.envName}-restaurants`,
      partitionKey: { name: 'place_id', type: dynamodb.AttributeType.STRING },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      // Demo data: tearing the stack down should remove the table too.
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });

    new ssm.StringParameter(this, 'RestaurantsTableName', {
      parameterName: ssmName(props.envName, 'restaurants-table'),
      stringValue: table.tableName,
    });

    // Reruns whenever its code changes; the data files are bundled in, so a data change reloads the table.
    const repoRoot = path.join(__dirname, '..', '..');
    const seedDir = path.join(repoRoot, 'infra', 'lambda', 'seed');
    const dataFiles = ['restaurants.json', 'menus.json'].map((f) => path.join(repoRoot, 'data', f));
    const seed = new triggers.TriggerFunction(this, 'Seed', {
      runtime: lambda.Runtime.PYTHON_3_12,
      architecture: lambda.Architecture.ARM_64,
      handler: 'handler.handler',
      code: lambda.Code.fromAsset(seedDir, {
        // Plain file copies, so they never need Docker; the image is required by the type but not used.
        bundling: {
          image: lambda.Runtime.PYTHON_3_12.bundlingImage,
          local: {
            tryBundle(outputDir: string) {
              fs.copyFileSync(path.join(seedDir, 'handler.py'), path.join(outputDir, 'handler.py'));
              for (const file of dataFiles) fs.copyFileSync(file, path.join(outputDir, path.basename(file)));
              return true;
            },
          },
        },
        // The data files are outside this folder: hash them too, so a data change makes a new asset.
        assetHashType: cdk.AssetHashType.OUTPUT,
      }),
      timeout: cdk.Duration.minutes(2),
      memorySize: 256,
      environment: { TABLE_NAME: table.tableName },
      logGroup: new logs.LogGroup(this, 'SeedLogs', {
        retention: logs.RetentionDays.ONE_WEEK,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      }),
      executeAfter: [table],
    });
    table.grantWriteData(seed);
    // After its write permission too (the role's policy), or the first run can be refused.
    seed.executeAfter(seed.role!);

    this.restaurantsTable = table;
  }
}
