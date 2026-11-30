/** Recommender agent (Strands TypeScript): ranks the places the Dietary agent kept and writes the pitch. */
import { BedrockAgentCoreApp } from 'bedrock-agentcore/runtime';
import { Agent } from '@strands-agents/sdk';
import { z } from 'zod';
import { runWithRequestIds } from './context.js';
import { loadModel } from './model/load.js';
import { getActivePromptContext, getPrompt } from './prompt-loader.js';
import { type Pick, RequestState } from './tools.js';

type Otel = typeof import('@opentelemetry/api');
let otel: Otel | null = null;
try {
  otel = await import('@opentelemetry/api'); // guarded like context.ts
} catch {
  // running without OpenTelemetry: no business attributes
}

// The whole ranking, both agent calls included, stops after this; the Concierge waits up to 25 s for the Recommender.
const AGENT_TIMEOUT_MS = 20000;

const keptSchema = z.looseObject({ place_id: z.string(), name: z.string() });
const requestSchema = z.looseObject({
  craving: z.record(z.string(), z.unknown()).default({}),
  kept: z.array(keptSchema).default([]),
  declined: z.array(z.string()).default([]), // names the diner just turned down (the Concierge excludes them)
  broadened_from: z.string().default(''), // the cuisine dropped on "recommend some": these picks are other cuisines
  refine: z.string().default('none'), // cheaper / closer / different / broaden
  userId: z.string().optional(),
  sessionId: z.string().optional(),
});
type Kept = z.infer<typeof keptSchema>;
type Result = { picks: Pick[]; pitch: string; error: string | null };

/** The fields that matter for ranking, so the prompt stays small. */
function summarize(place: Kept) {
  const keys = ['place_id', 'name', 'cuisine', 'neighborhood', 'distance_m', 'rating', 'spice_level', 'price_level',
    'avg_check_usd', 'diet_tags', 'allergens_handled', 'open_now', 'closes_at', 'open_24h'];
  return Object.fromEntries(keys.filter((k) => place[k] !== undefined).map((k) => [k, place[k]]));
}

// --- VegasEats business attributes ---
// Set on the request span (the active span inside process) once the picks are known.
function setBusinessAttributes(picks: Pick[]): void {
  try {
    otel?.trace.getActiveSpan()?.setAttribute('vegaseats.picks.count', picks.length);
  } catch {
    // telemetry must never fail the turn
  }
}
// --- end VegasEats business attributes ---

/** The managed prompt and its version on the request span: the Python agents' span processor does this for them. */
function setPromptAttributes(): void {
  try {
    const prompt = getActivePromptContext();
    const span = otel?.trace.getActiveSpan();
    if (prompt && span) {
      // Disable copying omni managed system pormpt in the spans, version alone is enough
      //span.setAttribute('llm.prompt_template.template', prompt.template);
      span.setAttribute('llm.prompt_template.version', prompt.version);
    }
  } catch {
    // telemetry must never fail the turn
  }
}

const app = new BedrockAgentCoreApp({
  invocationHandler: {
    requestSchema,
    // A plain async function (not a generator), so the runtime answers with one JSON body.
    async process(payload, context): Promise<Result> {
      const userId = payload.userId || 'anonymous'; // one value for the spans and the request context
      const sessionId = payload.sessionId ?? context.sessionId ?? ''; // the runtime always passes a context
      const log = context.log;
      // The runtime's HTTP server span is named after the method alone ("POST"); name it like the Python agents'.
      try {
        otel?.trace.getActiveSpan()?.updateName('POST /invocations');
      } catch {
        // telemetry must never fail the turn
      }
      return runWithRequestIds(userId, sessionId, async (): Promise<Result> => {
        if (!payload.kept.length) return { picks: [], pitch: '', error: 'no places to rank' };
        const kept = new Map(payload.kept.map((p) => [p.place_id, p]));
        const state = new RequestState(kept, (msg, err) =>
          err ? log.error({ err }, msg) : log.info(msg)
        );
        try {
          const systemPrompt = getPrompt('recommender_system'); // managed in prompts.json (Omni prompt management)
          if (!systemPrompt) throw new Error('prompts.json has no recommender_system prompt');
          setPromptAttributes();
          const agent = new Agent({
            model: loadModel(),
            name: 'Recommender',
            systemPrompt,
            tools: [state.tool()],
            printer: false,
          });
          const places = JSON.stringify(payload.kept.map(summarize));
          // One deadline for both calls: a cancelled run stops at the agent's next checkpoint (stopReason "cancelled").
          const cancelSignal = AbortSignal.timeout(AGENT_TIMEOUT_MS);
          const declined = payload.declined.length ? `\nDeclined: ${JSON.stringify(payload.declined)}` : '';
          const broadened = payload.broadened_from ? `\nBroadenedFrom: ${payload.broadened_from}` : '';
          const refine = payload.refine !== 'none' ? `\nRefine: ${payload.refine}` : '';
          const task = `Craving: ${JSON.stringify(payload.craving)}${declined}${broadened}${refine}\nPlaces: ${places}`;
          const result = await agent.invoke(task, { cancelSignal });
          if (!state.picks.length && !cancelSignal.aborted) {
            log.info({ reply: String(result).slice(0, 300) }, 'no submit_picks call yet, asking once more');
            await agent.invoke('You have not called submit_picks yet. Call it now with your picks and pitch.', {
              cancelSignal,
            });
          }
          if (cancelSignal.aborted) log.info(`recommender stopped after ${AGENT_TIMEOUT_MS} ms`);
        } catch (err) {
          log.error({ err }, 'recommender agent failed');
          if (!state.picks.length) return { picks: [], pitch: '', error: 'recommender failed' };
        }
        if (!state.picks.length || !state.pitch) {
          return { picks: [], pitch: '', error: 'recommender made no picks' };
        }
        setBusinessAttributes(state.picks);
        log.info({ picks: state.picks.map((p) => p.place_id) }, 'recommender picks');
        return { picks: state.picks, pitch: state.pitch, error: null };
      });
    },
  },
});

// AgentCore needs all interfaces (the SDK's default); scripts/local/agent.sh sets BIND_HOST=127.0.0.1 so a local run
// is reachable from this machine only, like the Python agents.
app.run({ port: parseInt(process.env.PORT ?? '8080'), host: process.env.BIND_HOST || undefined });
