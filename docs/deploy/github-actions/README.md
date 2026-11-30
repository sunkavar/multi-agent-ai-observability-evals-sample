# Deploy with GitHub Actions

A workflow in your fork builds the container images on a GitHub-hosted ARM64 runner (which has Docker) and runs
`cdk deploy --all` with short-lived AWS credentials from OIDC. The repository ships no `.github/workflows/`, so the
workflow runs only in a fork where you copy it in.

| Job | Runs on | What it does |
|---|---|---|
| `build` | every pull request, push to `main` and manual run | shellcheck, TypeScript build, offline `cdk synth`, the photo zip check. No AWS access |
| `deploy` | pushes to `main` and manual runs, after `build` | `cdk bootstrap` (optional), `cdk deploy --all`, then `scripts/smoke.sh` against the chat page. A manual run with `dry_run` only shows the `cdk diff` |

## Steps

Do the [prerequisites](../README.md#prerequisites) first. CDK bootstrap is optional here: the workflow can run it.

1. **Fork** this repository on GitHub.

2. **Deploy the role stack** once per account, from a shell with credentials for it (or AWS CloudShell):

   ```bash
   aws cloudformation deploy --stack-name vegaseats-github-deploy-role \
     --template-file docs/deploy/github-actions/github-oidc-role.yaml --capabilities CAPABILITY_IAM \
     --parameter-overrides GitHubRepository=<owner>/<repo> GitHubEnvironment=dev VegasEatsEnv=dev
   aws cloudformation describe-stacks --stack-name vegaseats-github-deploy-role \
     --query "Stacks[0].Outputs[?OutputKey=='RoleArn'].OutputValue" --output text
   ```

   Add these parameters when they apply:

   - `GitHubSubjectPrefix=<sub_claim_prefix>`: repositories created after July 15, 2026 use immutable OIDC subject
     claims, which put the owner and repository IDs in the token's subject. Check with
     `gh api repos/<owner>/<repo>/actions/oidc/customization/sub`; if it shows `"use_immutable_subject": true`, pass
     its `sub_claim_prefix`, or the deploy fails with "Not authorized to perform sts:AssumeRoleWithWebIdentity".
   - `ExistingOidcProviderArn=<arn>`: if the account already has the `token.actions.githubusercontent.com` provider
     (`aws iam list-open-id-connect-providers`). An account can have only one.
   - `CdkExecutionPolicyArn=<policy arn>`: the policy `cdk bootstrap` may give its CloudFormation execution role
     (default `AdministratorAccess`). Set the same ARN as `CDK_EXECUTION_POLICY_ARN` in step 3.
   - `AllowBootstrap=false`: if you bootstrapped yourself. Then also set `CDK_BOOTSTRAP=false` in step 3.

3. **Create the `dev` environment** in your fork: Settings > Environments > New environment.
   - Required reviewers: yourself, so every deploy waits for your approval.
   - Deployment branches: `main` only.
   - Variables: `AWS_ROLE_ARN` (the output above) and `AWS_REGION` (your Region). No secrets are needed.
   - Optional variables, applied on every deploy: `LOCAL_TUNNEL=true`, `TRAFFIC_GENERATOR=true`,
     `AURORA_AUTO_PAUSE_MINUTES=<5 to 1440>`, `PHOTO_KEY_ROTATION=<n>`, `AVAILABILITY_ZONES=<az>,<az>`,
     `CDK_EXECUTION_POLICY_ARN=<arn>`, `CDK_BOOTSTRAP=false`.

4. **Copy the workflow** into your fork and push:

   ```bash
   mkdir -p .github/workflows
   cp docs/deploy/github-actions/pipeline.yml .github/workflows/pipeline.yml
   git add .github/workflows/pipeline.yml && git commit -m "Add the deploy workflow" && git push origin main
   ```

   The push starts the workflow. Approve the `deploy` job when it asks. The first deploy takes about 30 minutes.

## What the role may do

The role trusts only tokens with audience `sts.amazonaws.com` and subject `repo:<owner>/<repo>:environment:dev`.

- `cdk-deploy`: assume the four CDK bootstrap roles (deploy, file publishing, image publishing, lookup) in your
  Region and us-east-1; describe the `CDKToolkit` and `VegasEats-<env>-*` stacks; read `/vegaseats/<env>/*` parameters.
- `smoke-test`: read the photo signing key, only the secret tagged for this environment in the Web stack.
- `cdk-bootstrap` (only with `AllowBootstrap=true`): create and update the `CDKToolkit` stack and the resources its
  template names (the `cdk-hnb659fds-*` roles, asset bucket, image repository and version parameter). The execution
  role may only get `CdkExecutionPolicyArn`. This is a strong grant; turn it off once the account is bootstrapped.

## Tear down

Delete the app's stacks (see [docs/cleanup.md](../../cleanup.md)), then the role stack:
`aws cloudformation delete-stack --stack-name vegaseats-github-deploy-role`.
