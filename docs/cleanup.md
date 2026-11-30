# Clean up

Delete everything VegasEats created in your account. Run these from a clone of your fork in a shell with
credentials for the account (AWS CloudShell works; no Docker needed). Add `-c envName=<env>` to every `cdk` command
if you changed `envName` from `dev`.

## 1. The app's stacks

```bash
export AWS_REGION=<your Region>
cd infra && npm ci
npx cdk destroy VegasEats-dev-Traffic -c trafficGenerator=true   # only if you deployed the traffic generator
npx cdk destroy --all
```

`cdk destroy --all` deletes the stacks in dependency order. To delete them one at a time instead, use this order:

1. `VegasEats-dev-Traffic` (if deployed, with `-c trafficGenerator=true`)
2. `VegasEats-dev-Agents` (the agents use the VPC and read the Web stack's signing key)
3. `VegasEats-dev-Web`
4. `VegasEats-dev-Edge` (in us-east-1; the Web stack uses its web ACL)
5. `VegasEats-dev-Services`
6. `VegasEats-dev-Database`
7. `VegasEats-dev-Data`
8. `VegasEats-dev-Network`

AgentCore VPC-mode network interfaces can stay for a few minutes after the runtimes are deleted, so deleting the
Network stack may fail on subnets or security groups. Wait a few minutes and run `npx cdk destroy --all` again.

## 2. The pipeline, if you used one

- **CodePipeline:** empty the artifact and access log buckets, then delete the stack (see
  [codepipeline/README.md](deploy/codepipeline/README.md#tear-down)).
- **GitHub Actions:** `aws cloudformation delete-stack --stack-name vegaseats-github-deploy-role`, and remove
  `.github/workflows/pipeline.yml` from your fork.

## 3. What is left behind

The stacks delete their own S3 buckets (with their objects), DynamoDB tables, Aurora cluster, CDK-managed log groups
and secrets: the CDK code sets `RemovalPolicy.DESTROY` on them and no snapshot is kept. These stay, and you can delete
them by hand:

- **Guardrail versions:** the Concierge's guardrail version has `RemovalPolicy.RETAIN` (`infra/lib/agents-stack.ts`).
  Check Amazon Bedrock > Guardrails for `vegaseats-dev-concierge` and delete it if it is still there.
- **Log groups created outside CDK:** the agents' runtime logs (`/aws/bedrock-agentcore/runtimes/vegaseats_*`), the
  chat API and other Lambda functions' `/aws/lambda/VegasEats-dev-*` groups, and `aws/spans`.
- **Secrets Manager:** the database secret and the photo signing key stay scheduled for deletion during their
  recovery window (up to 30 days). Delete them right away with
  `aws secretsmanager delete-secret --secret-id <arn> --force-delete-without-recovery`.
- **Account-wide tracing settings:** the Network stack turns on CloudWatch Transaction Search (a CloudWatch Logs
  resource policy and the X-Ray trace destination) and leaves it on, since other apps may use it.
- **CDK bootstrap:** the `CDKToolkit` stack, its S3 bucket and ECR repository (`cdk-hnb659fds-assets-*`,
  `cdk-hnb659fds-container-assets-*`) in your Region and us-east-1, with the uploaded files and images. Other CDK apps
  in the account share them; delete them only if nothing else uses CDK there. Empty the bucket and the repository
  first, then delete the `CDKToolkit` stack in each Region.
