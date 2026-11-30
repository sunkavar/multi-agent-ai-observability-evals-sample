# Deploy with AWS CodePipeline

A pipeline in your account deploys your fork on every push to one branch. CodeBuild builds the container images
(ARM64, on an ARM build host) and runs `cdk deploy --all`. Nothing runs on your machine but the AWS CLI.

```
GitHub fork --(CodeConnections)--> CodePipeline: Source --> Deploy (CodeBuild: npm ci, cdk deploy --all)
```

`template.yaml` creates:

- a CodeConnections connection to GitHub (unless you pass `ExistingConnectionArn`);
- an S3 artifact bucket: encrypted, public access blocked, TLS required, versioned, objects expire after 30 days;
- an S3 bucket for the artifact bucket's server access logs, with the same settings;
- a CodeBuild project (`aws/codebuild/amazonlinux-aarch64-standard:3.0`, privileged for Docker image builds) that
  runs [buildspec.yml](buildspec.yml) from your fork;
- a CodePipeline (V2, queued runs) with a Source and a Deploy stage, triggered by pushes to `Branch`.

## Steps

Do these from a shell with credentials for the account, or from AWS CloudShell. Do the
[prerequisites](../README.md#prerequisites) first, CDK bootstrap included.

1. **Fork** this repository on GitHub.

2. **Create the pipeline stack** (from a clone of your fork, or download `template.yaml`):

   ```bash
   aws cloudformation deploy --stack-name vegaseats-pipeline \
     --template-file docs/deploy/codepipeline/template.yaml --capabilities CAPABILITY_IAM \
     --parameter-overrides GitHubRepository=<owner>/<repo> Branch=main VegasEatsEnv=dev
   ```

   Optional: `CdkContextArgs="-c localTunnel=true"` (any cdk context flags from the README, applied on every
   deploy), `ExistingConnectionArn=<arn>` to reuse a GitHub connection you already completed.

3. **Complete the GitHub connection.** A new connection starts as `PENDING`. In the console, open Developer Tools >
   Settings > Connections, select `vegaseats-dev`, choose **Update pending connection**, and install or pick the AWS
   Connector for GitHub app with access to your fork. The status turns `AVAILABLE`.

4. **Start a deploy.** Push a commit to the branch, or choose **Release change** on the `vegaseats-dev` pipeline. The
   first deploy takes about 30 minutes. Follow it in the CodeBuild project's logs
   (`/aws/codebuild/vegaseats-dev-deploy`).

5. **Open the chat page:**
   `aws ssm get-parameter --name /vegaseats/dev/chat-url --query Parameter.Value --output text`.

## Permissions

- The CodeBuild role can only assume the four CDK bootstrap roles (`cdk-hnb659fds-{deploy,file-publishing,image-publishing,lookup}-role`,
  in your Region and in us-east-1), describe the `CDKToolkit` and `VegasEats-<env>-*` stacks, read the pipeline's
  source artifact, and write its own log group. The stacks themselves are created by the bootstrap's CloudFormation
  execution role, which has `AdministratorAccess` unless you bootstrapped with `--cloudformation-execution-policies`.
- The pipeline role can only read and write its artifact bucket, use the one GitHub connection, and start and read
  builds of the one CodeBuild project.
- Both roles trust their service only for this account and for this project or pipeline (`aws:SourceAccount`,
  `aws:SourceArn`).

## Tear down

1. Delete the app's stacks: see [docs/cleanup.md](../../cleanup.md).
2. Empty the two buckets (the stack's `ArtifactBucketName` and `AccessLogsBucketName` outputs), then delete the
   pipeline stack. Both buckets are versioned, so every object version and delete marker has to go; access logging is
   turned off first so no new log objects arrive while the stack is deleted:

   ```bash
   output() { aws cloudformation describe-stacks --stack-name vegaseats-pipeline \
     --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
   artifacts=$(output ArtifactBucketName) logs=$(output AccessLogsBucketName)
   aws s3api put-bucket-logging --bucket "$artifacts" --bucket-logging-status '{}'
   for bucket in "$artifacts" "$logs"; do
     while :; do
       batch=$(aws s3api list-object-versions --bucket "$bucket" --max-items 1000 --output json \
         --query '{Objects: [Versions, DeleteMarkers][][].{Key: Key, VersionId: VersionId}, Quiet: `true`}')
       [[ "$batch" == *'"Key"'* ]] || break
       aws s3api delete-objects --bucket "$bucket" --delete "$batch" > /dev/null
     done
   done
   aws cloudformation delete-stack --stack-name vegaseats-pipeline
   ```

   A GitHub connection you created with the stack is deleted with it; uninstall the GitHub app from your GitHub
   settings if nothing else uses it.
