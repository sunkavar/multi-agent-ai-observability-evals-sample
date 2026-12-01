# Observe and Evaluate Multi-Agent AI Apps

Sample code from AWS re:Invent 2026, session COP401.

VegasEats is a sample multi-agent application. Five agents on [Amazon Bedrock AgentCore](https://aws.amazon.com/bedrock/agentcore/)
and four microservices on Amazon ECS find, filter and recommend restaurants, with a dish to try at each. Ask it
"something spicy near the Strip under $40" or "sushi, walkable from Caesars". Every turn is traced end to end in
[Amazon CloudWatch Omni](https://aws.amazon.com/cloudwatch/omni/), from the chat page through the agents, the model
calls and the services.

All restaurants, menus, prices and ratings are synthetic. The restaurants are fictional, and any resemblance to a real
business is unintended. Use the sample to learn and experiment, not as a production service.

## Contents

- [Architecture](#architecture)
- [Get started](#get-started)
- [Prerequisites](#prerequisites)
- [Run it locally](#run-it-locally)
- [Deploy to AWS](#deploy-to-aws)
- [Repository layout](#repository-layout)
- [Clean up](#clean-up)
- [Resources](#resources)
- [License](#license)

## Architecture

![VegasEats architecture](docs/images/architecture.png)

A diner's chat goes through CloudFront and the chat-api Lambda function to the Concierge agent. The Concierge calls
three sub-agents and the microservices, and every hop sends OpenTelemetry (OTLP) telemetry to CloudWatch Omni. The
diagram's source is [docs/images/architecture.html](docs/images/architecture.html).

**Agents**

| Agent | Tech | Purpose |
|---|---|---|
| Concierge | LangGraph (Python) on AgentCore | Understands the request and coordinates the other agents |
| Finder | Strands (Python) on AgentCore | Finds candidate restaurants |
| Dietary | CrewAI (Python) on AgentCore | Applies diet, allergen and budget limits |
| Recommender | Strands (TypeScript) on AgentCore | Ranks and writes the pitch |
| Menu | Strands (Python) on AgentCore | Picks a dish to try at each pick, with its photo |

**Services**

| Service | Tech | Purpose |
|---|---|---|
| restaurant-svc | Python, ECS Fargate | Restaurant search |
| hours-svc | Python, ECS Fargate | Opening hours |
| pricing-svc | Java, ECS Fargate | Price tiers |
| recommendation-svc | Node.js, ECS Fargate | Asks the Recommender agent for picks and saves them |

## Get started

Pick how you want to run it. Start with way 1.

| Way | You need | Where you view it | What the trace shows |
|---|---|---|---|
| **1. Locally** | Bedrock access; no Docker, nothing deployed | Omni IDE extension | The five agents, with an in-memory stand-in for the services |
| **2. In your AWS account** | A GitHub fork, or Docker for a direct CDK deploy | Omni IDE extension or the Omni web console | Everything, including the chat page, services and databases |
| **3. Locally, with the services in the cloud** | Way 2 deployed first | Omni IDE extension | The agents on your machine, calling the deployed services and databases |

Ways 1 and 3 are in [docs/local.md](docs/local.md). Way 2 is in [docs/deploy](docs/deploy/README.md).

## Prerequisites

- Node.js 22, Python 3.12, [uv](https://docs.astral.sh/uv/) and the [AWS CLI v2](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html).
- An IDE with the **Amazon CloudWatch Omni** extension:

  | IDE | Install from |
  |---|---|
  | Kiro, Cursor | [Open VSX](https://open-vsx.org/extension/AmazonWebServices/amazon-cloudwatch-omni) (also has the `.vsix` download) |
  | VS Code | [Visual Studio Marketplace](https://marketplace.visualstudio.com/items?itemName=AmazonWebServices.amazon-cloudwatch-omni) |

  You can also search for **Amazon CloudWatch Omni** in your IDE's Extensions view. See
  [Develop with the IDE extension](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/omni-develop-with-the-ide-extension.html).
- AWS credentials in your shell for an account in a [Region VegasEats supports](docs/deploy/README.md#prerequisites)
  (the local scripts default to `us-east-1`), with access to the Bedrock model Claude Haiku 5.5. All five agents use it
  through its global cross-Region inference profile. To check:

  ```bash
  aws bedrock get-foundation-model-availability --model-id anthropic.claude-haiku-5-5 \
    --query '[modelId,authorizationStatus]' --output text
  ```

  It should say `AUTHORIZED`. If not, request access in the Bedrock console under Model access.

## Run it locally

1. Install the Omni extension in your IDE (see [Prerequisites](#prerequisites)). The Omni icon appears in the
   Activity Bar.
2. Open this repository in the IDE. In the Omni panel, set **Data source** to **Local**. Under **Settings**, open
   **Login** and choose **Connect** on the **Local dev environment** card. Pick the Region you will run in
   (`us-east-1` unless you changed it).
3. Open the **Configuration** panel and set:
   - **Command:** `scripts/run-local.sh`
   - **Port:** `18081`
   - **Schema:** **AgentCore**

   Save, then choose **Start**. The first start installs each agent's dependencies and takes a few minutes. When the
   status shows **Running**, all five agents are up.
4. Under **Playground**, open **Test Agent** and ask, for example, "spicy Thai near the Bellagio under $40".
5. Under **Explore**, open **Traces** and select the new trace to see the Concierge, the sub-agents, the model calls
   and the tool calls.

[docs/local.md](docs/local.md) has the details: ports, running against the real services in your account, and
inspecting traces and sessions in Omni.

## Deploy to AWS

Deploy the whole application to your account in one of three ways: AWS CodePipeline or GitHub Actions from your
GitHub fork (the container images build in the cloud, so you don't need Docker), or directly with CDK from your shell
(needs Docker). See [docs/deploy/README.md](docs/deploy/README.md) for the comparison, prerequisites and steps.

Once deployed, view the same traces in the Omni web console, or run the agents on your machine against the deployed
services ([way 3](docs/local.md#local-agents-with-the-real-services)).

## Repository layout

| Path | What it holds |
|---|---|
| `app/` | The five agents: `concierge`, `finder`, `dietary`, `recommender`, `menu` |
| `services/` | The four microservices |
| `web/` | The chat page |
| `data/` | The synthetic restaurants, menus and dish photos |
| `agentcore/` | The AgentCore configuration |
| `infra/` | The CDK app that deploys everything |
| `scripts/` | Run, deploy and test scripts |
| `docs/` | Local, deploy, clean-up and reference guides |

## Clean up

To delete what you deployed, see [docs/cleanup.md](docs/cleanup.md).

## Resources

- [Amazon CloudWatch Omni](https://aws.amazon.com/cloudwatch/omni/): product page.
- [Introducing Amazon CloudWatch Omni](https://aws.amazon.com/blogs/aws/introducing-amazon-cloudwatch-omni-ai-powered-observability-for-generative-ai-and-agentic-workloads/): launch blog post.
- [Set up CloudWatch Omni](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/omni-set-up-omni.html): domain and space setup for the web console.
- [Send AI agent telemetry to Omni](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/omni-send-ai-agent-telemetry.html).
- [Omni IDE extension](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/omni-develop-with-the-ide-extension.html):
  [VS Code Marketplace](https://marketplace.visualstudio.com/items?itemName=AmazonWebServices.amazon-cloudwatch-omni),
  [Open VSX](https://open-vsx.org/extension/AmazonWebServices/amazon-cloudwatch-omni).
- [Amazon Bedrock AgentCore](https://aws.amazon.com/bedrock/agentcore/) and its [Regions](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-regions.html).
- Agent frameworks: [Strands Agents](https://strandsagents.com), [LangGraph](https://www.langchain.com/langgraph), [CrewAI](https://www.crewai.com).
- [OpenTelemetry](https://opentelemetry.io).
- [INSTRUMENTATION.md](./INSTRUMENTATION.md): how the agents are instrumented with ADOT, the session ID across all five agents, and the business attributes.
- [docs/reference.md](docs/reference.md): how the agents, services, chat page and telemetry work, and other ways to run
  them: one agent at a time, the smoke test and the optional traffic generator.

## License

This project is licensed under the [MIT License](LICENSE).
