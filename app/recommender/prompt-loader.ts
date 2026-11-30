/**
 * Prompts from prompts.json (Omni prompt management), and the live version for the agent's spans.
 *
 * The file is the repository's own prompts.json; infra/lib/agents-stack.ts stages a copy into this agent's directory
 * for the container, so a deployed agent reads the same prompts. A missing file or entry gives "" (undefined for a
 * model): the agent then fails with a clear error, since its prompt lives only here. The Python agents'
 * app/<agent>/prompt_loader.py is the same thing; keep them in sync.
 */
import { AsyncLocalStorage } from 'node:async_hooks';
import * as fs from 'node:fs';
import * as path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));

interface Message {
  role: string;
  content: string;
}

interface PromptEntry {
  messages?: Message[];
  history?: { versionId?: string; messages?: Message[] }[];
  model?: { providerId: string; modelId: string; parameters?: Record<string, unknown> };
  _templateMessages?: Message[];
}

let cache: Record<string, PromptEntry> | null = null;
let cacheKey: string | null = null;
const active = new AsyncLocalStorage<{ template: string; version: string }>();

/**
 * OMNI_PROMPTS_OVERRIDE, else the repository's prompts.json, else the nearest one up (the container's own copy).
 *
 * The repository's file wins over the copy agents-stack.ts stages into this directory, so editing the repository's
 * file (what Omni Studio does) always takes effect locally, however recently a synth staged its copy.
 */
function promptsPath(): string | null {
  const override = process.env.OMNI_PROMPTS_OVERRIDE;
  if (override) return override;
  let nearest: string | null = null;
  for (let dir = HERE; ; dir = path.dirname(dir)) {
    const candidate = path.join(dir, 'prompts.json');
    if (nearest === null && fs.existsSync(candidate)) nearest = candidate;
    if (fs.existsSync(path.join(dir, '.git'))) return fs.existsSync(candidate) ? candidate : nearest;
    if (path.dirname(dir) === dir) return nearest;
  }
}

/** The prompts, re-read when the file changes. A half-written file (saved while editing) keeps the last good one. */
function load(): Record<string, PromptEntry> {
  try {
    const file = promptsPath();
    const key = file ? `${file}:${fs.statSync(file).mtimeMs}` : null;
    if (key !== cacheKey) {
      cache = file ? (JSON.parse(fs.readFileSync(file, 'utf8')) as Record<string, PromptEntry>) : {};
      cacheKey = key;
    }
  } catch {
    cache ??= {};
  }
  return cache ?? {}; // no file found at all: nothing is managed
}

/** The prompt's system message, and the version for this request's spans. "" when it isn't managed. */
export function getPrompt(name: string): string {
  const data = load()[name] ?? {};
  const messages = data.messages ?? [];
  const history = data.history ?? [];
  const template = messages.map((m) => `[${m.role}]: ${m.content}`).join('\n');
  let version: string;
  if (history.length > 0) {
    const last = history[history.length - 1];
    version = last.versionId ?? `${name}-v${history.length}`;
    if (last.messages !== undefined) {
      const normalize = (msgs: Message[]) => msgs.map((m) => `${m.role}:${m.content}`).join('\n');
      if (normalize(data._templateMessages ?? messages) !== normalize(last.messages)) version += '-draft';
    }
  } else {
    version = `${name}-v1`;
  }
  active.enterWith({ template, version });
  return messages.find((m) => m.role === 'system')?.content ?? '';
}

/** { providerId, modelId, parameters } for the prompt, or undefined when it isn't managed. */
export function getModelConfig(name: string): PromptEntry['model'] | undefined {
  return load()[name]?.model;
}

/** The template and version the last getPrompt call in this context loaded, for the agent's spans. */
export function getActivePromptContext(): { template: string; version: string } | undefined {
  return active.getStore();
}
