/**
 * Per-request user and session IDs: on the current span, in baggage, and on every service call.
 * TypeScript counterpart of the Python agents' context.py; keep them in sync.
 */
import { AsyncLocalStorage } from 'node:async_hooks';

type Otel = typeof import('@opentelemetry/api');
type Ids = { userId: string; sessionId: string };

let otel: Otel | null = null;
try {
  otel = await import('@opentelemetry/api'); // the same API instance ADOT registers its tracer provider with
} catch {
  // running without OpenTelemetry: spans are simply not tagged
}

const ids = new AsyncLocalStorage<Ids>();

/** Run `fn` with the IDs recorded for service headers and, with OpenTelemetry, on the span and in baggage. */
export function runWithRequestIds<T>(userId: string | undefined, sessionId: string | undefined, fn: () => T): T {
  const current: Ids = { userId: userId ?? '', sessionId: sessionId ?? '' };
  if (!otel) return ids.run(current, fn);
  const { context, propagation, trace } = otel;
  const span = trace.getActiveSpan();
  let bag = propagation.getBaggage(context.active()) ?? propagation.createBaggage();
  if (current.userId) {
    span?.setAttribute('user.id', current.userId);
    bag = bag.setEntry('user.id', { value: current.userId });
  }
  if (current.sessionId) {
    span?.setAttribute('session.id', current.sessionId);
    bag = bag.setEntry('session.id', { value: current.sessionId });
  }
  return ids.run(current, () => context.with(propagation.setBaggage(context.active(), bag), fn));
}

export function serviceHeaders(): Record<string, string> {
  const current = ids.getStore();
  const headers: Record<string, string> = {};
  if (current?.userId) headers['x-vegaseats-user-id'] = current.userId;
  if (current?.sessionId) headers['x-vegaseats-session-id'] = current.sessionId;
  return headers;
}
