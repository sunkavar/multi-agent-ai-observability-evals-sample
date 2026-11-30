# Deploy to AWS

Three ways to deploy VegasEats to your account.

| | [AWS CodePipeline](codepipeline/README.md) | [GitHub Actions](github-actions/README.md) | [CDK from your shell](#deploy-directly-with-cdk) |
|---|---|---|---|
| Builds the images on | CodeBuild (ARM64) in your account | A GitHub-hosted ARM64 runner | Your machine |
| Docker needed | No | No | Yes, with Buildx and ARM64 |
| AWS access | The CodeBuild project's IAM role | OIDC to an IAM role; no stored keys | Your own credentials |
| Deploys when | Every push to the branch you pick | Pushes to `main` and manual runs, after your approval | You run the command |
| You set up | One CloudFormation stack, then complete the GitHub connection in the console | One CloudFormation stack, a GitHub environment, and the workflow file | Docker and the CDK bootstrap |
| Needs a GitHub fork | Yes | Yes | No |

Pick CodePipeline to keep everything in your AWS account. Pick GitHub Actions if you already work in GitHub and want
a review step before each deploy. Pick CDK from your shell for the fewest moving parts, if you have Docker.

## Prerequisites

- **An AWS account and a Region** with AgentCore Runtime and Memory: us-east-1, us-east-2, us-west-2, ca-central-1,
  sa-east-1, eu-central-1, eu-west-1, eu-west-2, eu-west-3, eu-north-1, ap-south-1, ap-southeast-1, ap-southeast-2,
  ap-northeast-1 or ap-northeast-2 ([AgentCore Regions](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-regions.html)).
- **Bedrock model access** to Claude Haiku 5.5 in that Region. Check:

  ```bash
  aws bedrock get-foundation-model-availability --model-id anthropic.claude-haiku-5-5 \
    --query '[modelId,authorizationStatus]' --output text   # AUTHORIZED
  ```

- **CDK bootstrap**, once per account, in your Region and in us-east-1 (the `Edge` stack always deploys there). From
  a clone of your fork, in AWS CloudShell or any shell with credentials and Node.js 22:

  ```bash
  export AWS_REGION=<your Region>
  ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
  (cd infra && npm ci && npx cdk bootstrap aws://$ACCOUNT/$AWS_REGION aws://$ACCOUNT/us-east-1)
  ```

  The GitHub Actions workflow can run this step for you.

## What gets deployed

`cdk deploy --all` creates seven stacks named `VegasEats-<env>-*` (`dev` by default):

- `Network`: VPC with one NAT gateway, and CloudWatch Transaction Search turned on for the account.
- `Data` and `Database`: the restaurants in DynamoDB, the saved picks in Aurora Serverless v2.
- `Services`: the four microservices on ECS Fargate (ARM64) behind an internal load balancer.
- `Edge` (us-east-1) and `Web`: the chat page on CloudFront with a WAF web ACL, its API on Lambda, and the dish photos.
- `Agents`: the five agents on AgentCore Runtime, with the Concierge's memory and guardrail.

The first deploy takes about 30 minutes. The chat page's URL is in Systems Manager:
`aws ssm get-parameter --name /vegaseats/dev/chat-url --query Parameter.Value --output text`. Allow about 10 minutes
before the first spans show up in CloudWatch.

The page is public: anyone with the URL can chat. A WAF rule allows 2000 `/api/` requests per source IP in 5 minutes
(`-c chatRateLimit=<n>` on the Edge stack), and at most 50 chats run at once. Each chat calls the Bedrock model,
so [clean up](../cleanup.md) when you are done.

Context flags, set in the pipeline's parameters or variables, apply to every deploy: `-c localTunnel=true` (the
instance for [local agents against the real services](../local.md#local-agents-with-the-real-services)),
`-c auroraAutoPauseMinutes=720` (keeps the database awake for 12 hours), `-c trafficGenerator=true` (a short chat every
5 minutes, so there are always recent traces).

## Deploy directly with CDK

Deploy from your own shell, without a pipeline. Unlike the pipelines, this builds the container images on your
machine, so it needs Docker with Buildx and ARM64 support, running.

1. Finish the [prerequisites](#prerequisites), including the CDK bootstrap, with Node.js 22 and AWS credentials in
   your shell.
2. Install the CDK app's dependencies:

   ```bash
   cd infra && npm ci
   ```

3. Deploy all seven stacks, in your Region (the first deploy takes about 30 minutes):

   ```bash
   AWS_REGION=<your Region> npx cdk deploy --all
   ```

   Add context flags to the same command, for example `-c localTunnel=true` for local agents against the real
   services. The flags are listed above.
4. Get the chat page's URL:

   ```bash
   aws ssm get-parameter --name /vegaseats/dev/chat-url --query Parameter.Value --output text
   ```

To redeploy only the services and agents after a code change, run `scripts/deploy.sh` from the repository root
(`--dry-run` shows a diff first). To remove everything, see [docs/cleanup.md](../cleanup.md).

## Clean up

To delete everything, see [docs/cleanup.md](../cleanup.md).
