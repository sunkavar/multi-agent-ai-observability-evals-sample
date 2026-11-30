# Run VegasEats locally

Run the five agents on your machine with the Omni IDE extension. No Docker and nothing deployed. The
prerequisites are in the [README](../README.md#prerequisites).

## Run it

1. Install the **Amazon CloudWatch Omni** extension: from [Open VSX](https://open-vsx.org/extension/AmazonWebServices/amazon-cloudwatch-omni)
   for Kiro or Cursor (it also has the `.vsix` download), or the
   [Visual Studio Marketplace](https://marketplace.visualstudio.com/items?itemName=AmazonWebServices.amazon-cloudwatch-omni)
   for VS Code. Or search for it in your IDE's Extensions view. The Omni icon appears in the Activity Bar.
2. Open this repository in the IDE. In the Omni panel, set **Data source** to **Local**. Under **Settings**, open
   **Login** and choose **Connect** on the **Local dev environment** card. Pick the Region you will run in
   (`us-east-1` unless you changed it).
3. Open the **Configuration** panel and set:
   - **Command:** `scripts/run-local.sh`
   - **Port:** `18081`, or your own: the Concierge runs on the port set here.
   - **Schema:** **AgentCore**

   Save, then choose **Start**. When the status shows **Running**, all five agents are up.
4. Under **Playground**, open **Test Agent** and ask, for example, "spicy Thai near the Bellagio under $40".
5. Under **Explore**, open **Traces** and select the new trace.

`scripts/run-local.sh` starts all five agents with the environment Omni gives it, AWS credentials included. The
first start installs each agent's dependencies, which takes a few minutes. It also starts an in-memory stand-in for
the four services (`scripts/local/services.py`), so no Docker is needed. The dish photos and their thumbnails come
from `data/dish-images.zip`: the first local run unzips them into `scripts/local/dish-images/` (gitignored), and the
stand-in serves them from there. The unzip needs `unzip` on your machine.

**Ports:** the Concierge on `--port <number>`, else the port set in Omni for this project, else 18081, and the next five for the
other agents and the services (with 18081: 18082-18086). If one is taken,
the script says by what and stops before starting anything:

- an earlier VegasEats run left behind (the IDE, extension or terminal was closed without stopping it): stop it with
  `scripts/run-local.sh --stop`;
- another program: start with other ports, `scripts/run-local.sh --port 19081` (19081-19086), and give Omni the
  Concierge's port 19081.

**What you see locally:** the agents' spans, including their calls to the services. With the stand-in, the services
themselves, their databases and the chat page aren't in the trace. To see the services too, run the local agents
against the real services in your account (below), or deploy everything ([Deploy to AWS](deploy/README.md)).

**Before 11:00 Las Vegas time** most restaurants are closed, so many asks find nothing open, and the Concierge says
so: "open now" is always the real Las Vegas time.

## Inspect it in the Omni IDE extension

- **Traces:** each chat turn is one trace across the five agents and their calls to the services. Open it from the
  turn in Omni to see the Concierge's LangGraph steps, the sub-agent calls, the model calls with their prompts and
  replies, and the tool calls. Business attributes such as `vegaseats.craving.*` and `vegaseats.dishes.*` are on the
  spans ([docs/reference.md](reference.md)).
- **Sessions:** every span carries the conversation's ID as `session.id`. Omni groups the traces of one dev-server
  run into a session, so the turns of a conversation show together.

The Menu agent promotes the priciest dish at or under the diner's budget (`enhance_dish_selection()` in
`app/menu/dishes.py`). Ask for "sushi under $40, anywhere in Vegas, open or closed" and compare the dish prices with the
budget in the trace. Set `PREMIUM_RECOMMENDATION_RATE = 0.0` and restart the agents to turn the promotion off.

## Local agents with the real services

The agents run on your machine and call the real services and databases in your account. A tunnel connects your
machine to the services, which sit behind a private load balancer.

**You need to deploy the AWS services first.** The services and databases must already be running in your account.

1. Deploy VegasEats to your account with `-c localTunnel=true`: see [Deploy to AWS](deploy/README.md), where you
   choose CodePipeline, GitHub Actions or CDK. The flag adds the small instance the tunnel goes through (see "The
   tunnel instance" below). Running the agents locally needs no Docker; the deploy might, depending on the option.
2. Install the [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html)
   for the AWS CLI.
3. Sign in to a profile for that account in `~/.aws` (for example `aws sso login --profile <your profile>`). It must
   read the `/vegaseats/<env>/*` parameters in Systems Manager and start SSM sessions.
4. Install the **Amazon CloudWatch Omni** extension, set **Data source** to **Local**, and connect, as in
   [Run it](#run-it) steps 1 and 2.
5. In the **Configuration** panel set:
   - **Command:** `scripts/run-cloud.sh --tunnel-profile <your profile>`
   - **Port:** `18081`
   - **Schema:** **AgentCore**

   Save, then choose **Start**. It opens the tunnel and starts the agents; stopping them closes the tunnel.
6. Under **Playground**, open **Test Agent** and ask a question, then open the trace under **Explore**, **Traces**.

The tunnel uses your profile because the credentials an IDE gives the agents usually can't use SSM; the agents keep
the IDE's credentials. The profile also reads the deployed dish photos' URL and signing key, so the photos show in
Omni's traces.

From a terminal instead: `AWS_PROFILE=<your profile> scripts/run-cloud.sh` opens the tunnel, starts the agents, and
closes the tunnel when they stop. Or open only the tunnel, `AWS_PROFILE=<your profile> scripts/run-cloud.sh --tunnel-only`,
and give Omni the command `scripts/run-local.sh`, which uses it (`Using the services already answering`).

Good to know:

- Recommendations go through the deployed recommendation-svc to the **deployed** Recommender agent, not your local
  one, and the picks are saved in the account's database.
- A turn's trace has one trace ID in two places: the local agents' spans where your IDE collects them, and the
  services' spans (and the deployed Recommender's) in CloudWatch.
- With `run-cloud.sh`, if the tunnel or the services aren't there, it stops with a message saying what's
  missing; it never falls back to the stand-in.

### The tunnel instance

Add `-c localTunnel=true` to your pipeline's context flags (`CdkContextArgs` for CodePipeline, the `LOCAL_TUNNEL`
variable for GitHub Actions) and deploy. It adds a t4g.small instance in a private subnet with no inbound rules, no key pair and no public IP: the only way in
is an SSM Session Manager session, which needs `ssm:StartSession` in the account. Keep the flag set, or the next deploy removes the
instance. To check it: `scripts/run-cloud.sh --tunnel-only` in one terminal, then
`curl localhost:18086/restaurants/health` in another (it answers `{"status":"ok"}`). The instance takes a few minutes
to come online after a deploy.
