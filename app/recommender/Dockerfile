FROM public.ecr.aws/docker/library/node:22-slim AS build
WORKDIR /build
COPY package.json package-lock.json ./
RUN npm ci
COPY tsconfig.json main.ts context.ts prompt-loader.ts tools.ts ./
COPY model ./model
RUN npx tsc

FROM public.ecr.aws/docker/library/node:22-slim

WORKDIR /app

ENV NODE_ENV=production \
    DOCKER_CONTAINER=1

RUN userdel -r node 2>/dev/null || true
RUN useradd -m -u 1000 bedrock_agentcore

COPY package.json package-lock.json ./
RUN npm ci --omit=dev && npm cache clean --force

COPY --from=build --chown=bedrock_agentcore:bedrock_agentcore /build/dist ./dist

# The managed prompts (the agent's only prompts), staged here by infra/lib/agents-stack.ts; required.
COPY prompts.json ./

USER bedrock_agentcore

# AgentCore service contract ports (HTTP, MCP, A2A):
# https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-service-contract.html
EXPOSE 8080 8000 9000

# A runtime env var named OTEL_RESOURCE_ATTRIBUTES would replace AgentCore's identity, so ours is appended to it.
# ESM app under ADOT: --import registers the SDK, the loader hook instruments ES modules.
CMD ["sh", "-c", "export OTEL_RESOURCE_ATTRIBUTES=\"${OTEL_RESOURCE_ATTRIBUTES}${OTEL_RESOURCE_ATTRIBUTES:+${VEGASEATS_RESOURCE_ATTRIBUTES:+,}}${VEGASEATS_RESOURCE_ATTRIBUTES}\" && exec node --import @aws/aws-distro-opentelemetry-node-autoinstrumentation/register \
     --experimental-loader=@opentelemetry/instrumentation/hook.mjs dist/main.js"]
