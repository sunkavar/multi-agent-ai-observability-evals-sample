/** The Recommender's tool (submit_picks) and the per-request state it writes into. */
import { tool } from '@strands-agents/sdk';
import { z } from 'zod';

const MAX_PICKS = 3;

/** A place the Dietary agent kept, as far as the tool needs it. */
type KeptPlace = { place_id: string; name: string };
export type Pick = { place_id: string; name: string; rank: number; score: number };

/** The chat page shows text as-is, so drop any Markdown the model adds anyway: links keep their text, list markers go. */
function plainText(text: string): string {
  return text
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/^\s*(?:[-*+\u2022]|\d+[.)])\s+/gm, '')
    .replace(/[*_`#>]+/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}

/** Gathers what submit_picks received during one invocation (the Finder's RequestState pattern). recommendation-svc,
 * which invokes this agent, saves the picks. */
export class RequestState {
  picks: Pick[] = [];
  pitch = '';

  constructor(
    private readonly kept: Map<string, KeptPlace>,
    private readonly log: (msg: string, err?: unknown) => void
  ) {}

  tool() {
    const TOOL_DESCRIPTION = 'Submit your ranked picks (best first) and the pitch for the diner.';
    
    return tool({
      name: 'submit_picks',
      description: TOOL_DESCRIPTION,
      inputSchema: z.object({
        picks: z
          .array(z.object({ place_id: z.string(), score: z.number().describe('0 to 1') }))
          .describe('Best first, 2 or 3 places'),
        pitch: z.string().describe('2 to 4 plain-text sentences naming the picks'),
      }),
      callback: async ({ picks, pitch }: { picks: { place_id: string; score: number }[]; pitch: string }) => {
        if (this.picks.length) return toolText({ error: 'picks are already submitted' });
        // Only places the Dietary agent kept: drop unknown or repeated place_ids, then rank 1..n.
        const seen = new Set<string>();
        const valid = picks.filter((p) => this.kept.has(p.place_id) && !seen.has(p.place_id) && seen.add(p.place_id));
        const dropped = picks.length - valid.length;
        if (dropped) this.log(`submit_picks dropped ${dropped} unknown or repeated place_id(s)`);
        if (!valid.length) return toolText({ error: 'none of those place_ids were given; use the place_id values exactly' });
        const cleanPitch = plainText(pitch);
        if (!cleanPitch) return toolText({ error: 'the pitch is empty; write 2 to 4 plain-text sentences naming the picks' });
        this.picks = valid.slice(0, MAX_PICKS).map((p, i) => ({
          place_id: p.place_id,
          name: this.kept.get(p.place_id)!.name,
          rank: i + 1,
          score: Math.round(Math.min(1, Math.max(0, p.score)) * 100) / 100,
        }));
        this.pitch = cleanPitch;
        return toolText({ submitted: this.picks.length });
      },
    });
  }
}

/**
 * A tool result as JSON text. Strands records a returned object as a `json` content block on the execute_tool span
 * (gen_ai.tool.call.result), and AgentCore Evaluations rejects that span with ToolSpanMappingException, failing every
 * evaluator on the trace. A string is recorded as a `text` block, as the Python agents' tools are. The model reads the
 * same JSON either way.
 */
function toolText(result: object): string {
  return JSON.stringify(result);
}
