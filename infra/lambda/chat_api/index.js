// chat-api: forwards a chat turn to the Concierge and streams its events back (SSE), or one JSON body for scripts.
// POST /api/user hands out the next readable user ID (user-1, user-2, ...) for a QR scan.
'use strict';

const { BedrockAgentCoreClient, InvokeAgentRuntimeCommand } = require('@aws-sdk/client-bedrock-agentcore');
const { DynamoDBClient, UpdateItemCommand } = require('@aws-sdk/client-dynamodb');
const { GetParameterCommand, SSMClient } = require('@aws-sdk/client-ssm');

// The ADOT layer starts the SDK; its API copy is bundled inside the layer's wrapper, so the function ships its own.
let otel = null;
try {
  otel = require('@opentelemetry/api');
} catch {
  /* running without OpenTelemetry */
}
const tracer = otel && otel.trace.getTracer('vegaseats.chat_api');

const THROTTLE_CODES = new Set(['ThrottlingException', 'TooManyRequestsException', 'ServiceQuotaExceededException']);
const ENV_NAME = process.env.VEGASEATS_ENV || 'dev';
const MAX_PROMPT = 500;
const ID_PATTERN = /^(?:user-[0-9]{1,12}|[A-Za-z0-9-]{8,100})$/; // user-<n>, or 8-100 letters, digits and hyphens
const SOURCE_PATTERN = /^[a-z0-9-]{1,20}$/; // where the browser came from, e.g. "qr" (same rule as the page)
// Fail before the 60 s Lambda and CloudFront timeouts. maxAttempts 1 means no retries, so the agent never runs twice.
const TURN_TIMEOUT_MS = 50000;
const UNAVAILABLE = 'The concierge is unavailable right now. Please try again.';
const ssm = new SSMClient({});
const agentcore = new BedrockAgentCoreClient({ maxAttempts: 1 });
let conciergeArn = null;
// One counter item, incremented atomically. Without a table (run outside AWS) a counter in this process stands in.
const COUNTER_TABLE = process.env.USER_COUNTER_TABLE || '';
const dynamodb = COUNTER_TABLE ? new DynamoDBClient({}) : null;
let localCount = 0;

async function nextUserNumber() {
  if (!dynamodb) return ++localCount;
  const out = await dynamodb.send(new UpdateItemCommand({
    TableName: COUNTER_TABLE,
    Key: { id: { S: 'users' } },
    UpdateExpression: 'ADD n :one',
    ExpressionAttributeValues: { ':one': { N: '1' } },
    ReturnValues: 'UPDATED_NEW',
  }));
  return Number(out.Attributes.n.N);
}

async function newUser(responseStream) {
  try {
    const userId = `user-${await nextUserNumber()}`;
    const span = otel && otel.trace.getActiveSpan();
    if (span) span.setAttribute('user.id', userId);
    return reply(responseStream, 200, { userId });
  } catch (err) {
    const code = errorCode(err);
    console.error(`user counter failed: ${code}`);
    if (THROTTLE_CODES.has(code) || code === 'ProvisionedThroughputExceededException') {
      return reply(responseStream, 429, { error: 'Busy right now. Try again in a few seconds.' });
    }
    return reply(responseStream, 500, { error: 'Could not create a user ID.' });
  }
}

async function getConciergeArn() {
  if (conciergeArn === null) {
    const out = await ssm.send(new GetParameterCommand({ Name: `/vegaseats/${ENV_NAME}/agents/concierge-arn` }));
    conciergeArn = out.Parameter.Value;
  }
  return conciergeArn;
}

function traceId() {
  const span = otel && otel.trace.getActiveSpan();
  const ctx = span && span.spanContext();
  return ctx && otel.isSpanContextValid(ctx) ? ctx.traceId : null;
}

function errorCode(err) {
  return (err && (err.name || err.Code || err.code)) || 'Error';
}

function reply(responseStream, status, body) {
  const out = awslambda.HttpResponseStream.from(responseStream, {
    statusCode: status,
    headers: { 'content-type': 'application/json' },
  });
  out.write(JSON.stringify(body));
  out.end();
}

// Yields each event of a server-sent-events body (`data: <json>` blocks separated by a blank line).
async function* sseEvents(body) {
  const decoder = new TextDecoder();
  let buffered = '';
  for await (const chunk of body) {
    buffered += decoder.decode(chunk, { stream: true }).replace(/\r\n/g, '\n');
    let end;
    while ((end = buffered.indexOf('\n\n')) >= 0) {
      const block = buffered.slice(0, end);
      buffered = buffered.slice(end + 2);
      const data = block.split('\n').filter((l) => l.startsWith('data:')).map((l) => l.slice(5).trimStart()).join('\n');
      if (data) yield JSON.parse(data);
    }
  }
}

// The Concierge's events, as they arrive. It streams them (SSE); a JSON body ({"events": [...]}) also works.
async function* conciergeEvents(response) {
  if ((response.contentType || '').includes('text/event-stream')) {
    for await (const event of sseEvents(response.response)) {
      // The AgentCore SDK reports a failure inside the stream as {"error": ..., "error_type": ...}.
      yield event && typeof event === 'object' && event.type ? event : { type: 'error', error: UNAVAILABLE };
    }
  } else {
    const body = JSON.parse(await response.response.transformToString());
    for (const event of (body && body.events) || []) yield event;
  }
}

// One turn. The `invoke concierge` span ends after the last event and is INTERNAL: the SDK's span draws the edge.
async function runTurn(prompt, userId, sessionId, onStart, onEvent) {
  const input = {
    agentRuntimeArn: await getConciergeArn(),
    qualifier: 'prod', // the Concierge's prod endpoint (infra/lib/agents-stack.ts)
    runtimeSessionId: sessionId,
    contentType: 'application/json',
    accept: 'text/event-stream, application/json',
    payload: Buffer.from(JSON.stringify({ prompt, userId, sessionId })),
  };
  const call = async () => {
    const abortSignal = AbortSignal.timeout(TURN_TIMEOUT_MS);
    const response = await agentcore.send(new InvokeAgentRuntimeCommand(input), { abortSignal });
    onStart();
    for await (const event of conciergeEvents(response)) onEvent(event);
  };
  if (!tracer) return call();
  // ADOT copies these baggage entries onto the spans started below.
  const bag = otel.propagation.createBaggage({ 'user.id': { value: userId }, 'session.id': { value: sessionId } });
  const ctx = otel.propagation.setBaggage(otel.context.active(), bag);
  const attributes = {
    'user.id': userId,
    'session.id': sessionId,
  };
  return otel.context.with(ctx, () =>
    tracer.startActiveSpan('invoke concierge', { kind: otel.SpanKind.INTERNAL, attributes }, async (span) => {
      try {
        return await call();
      } catch (err) {
        span.recordException(err);
        span.setStatus({ code: otel.SpanStatusCode.ERROR });
        throw err;
      } finally {
        span.end();
      }
    })
  );
}

function parseBody(event) {
  try {
    const raw = event.isBase64Encoded ? Buffer.from(event.body || '', 'base64').toString() : event.body || '{}';
    const body = JSON.parse(raw || '{}');
    return body && typeof body === 'object' && !Array.isArray(body) ? body : null;
  } catch {
    return null;
  }
}

exports.handler = awslambda.streamifyResponse(async (event, responseStream) => {
  if (event.rawPath === '/api/user') {
    const method = event.requestContext && event.requestContext.http && event.requestContext.http.method;
    return method === 'POST' ? newUser(responseStream) : reply(responseStream, 405, { error: 'use POST' });
  }
  const body = parseBody(event);
  if (!body) return reply(responseStream, 400, { error: 'invalid JSON' });
  const { prompt = '', userId = '', sessionId = '' } = body;
  if (![prompt, userId, sessionId].every((v) => typeof v === 'string')) {
    return reply(responseStream, 400, { error: 'invalid fields' });
  }
  if (!prompt || prompt.length > MAX_PROMPT) {
    return reply(responseStream, 400, { error: `prompt is required (max ${MAX_PROMPT} characters)` });
  }
  if (!ID_PATTERN.test(userId) || !ID_PATTERN.test(sessionId) || sessionId.length < 33) {
    return reply(responseStream, 400, { error: 'invalid userId or sessionId' });
  }
  const span = otel && otel.trace.getActiveSpan();
  if (span) {
    span.setAttribute('user.id', userId);
    span.setAttribute('session.id', sessionId);
    if (typeof body.source === 'string' && SOURCE_PATTERN.test(body.source)) {
      span.setAttribute('vegaseats.entry.source', body.source); // optional; anything else is ignored
    }
  }
  try {
    await getConciergeArn(); // resolved on its own: a missing or unreadable parameter is a setup problem, not a busy concierge
  } catch (err) {
    const code = errorCode(err);
    console.error(`concierge ARN lookup failed: ${code}`);
    if (THROTTLE_CODES.has(code)) return reply(responseStream, 429, { error: 'Busy right now. Try again in a few seconds.' });
    if (code === 'ParameterNotFound') {
      return reply(responseStream, 503, { error: "The concierge isn't deployed yet. Please try again later." });
    }
    return reply(responseStream, 500, { error: 'The chat service is misconfigured. Please try again later.' });
  }

  const streaming = /text\/event-stream/.test((event.headers && event.headers.accept) || '');
  const id = traceId();
  let out = null; // the SSE stream, opened once the Concierge answers (until then an error can still set the status)
  const events = [];
  let failed = false; // an error event from the Concierge: JSON callers get a 502
  const send = (e) => out.write(`data: ${JSON.stringify(e)}\n\n`);
  try {
    await runTurn(
      prompt,
      userId,
      sessionId,
      () => {
        if (!streaming) return;
        out = awslambda.HttpResponseStream.from(responseStream, {
          statusCode: 200,
          headers: { 'content-type': 'text/event-stream', 'cache-control': 'no-cache' },
        });
        send({ type: 'turn', traceId: id }); // first, so the page has the trace ID even if the turn fails later
      },
      (e) => {
        if (streaming) return send(e);
        if (e.type === 'error') failed = true;
        else if (e.type !== 'step' && e.type !== 'delta') events.push(e); // JSON callers: no live steps or text pieces
      }
    );
    if (streaming) return out.end();
    // JSON callers check the status, so a late failure or a missing answer is still a failed turn.
    if (failed || !events.some((e) => e.type === 'final')) {
      console.error(`concierge turn ended without an answer (prompt length ${prompt.length})`);
      return reply(responseStream, 502, { error: UNAVAILABLE });
    }
    return reply(responseStream, 200, id ? { events, traceId: id } : { events });
  } catch (err) {
    const code = errorCode(err);
    console.error(`concierge call failed: ${code} (prompt length ${prompt.length})`);
    const busy = THROTTLE_CODES.has(code);
    const message = busy
      ? 'Busy right now. Try again in a few seconds.'
      : UNAVAILABLE;
    if (out) {
      send({ type: 'error', error: message });
      return out.end();
    }
    return reply(responseStream, busy ? 429 : 502, { error: message });
  }
});
