'use strict';
// Ask the Recommender agent to rank and pitch: InvokeAgentRuntime, or HTTP to a local agent when RECOMMENDER_URL is set.

const crypto = require('node:crypto');
const { BedrockAgentCoreClient, InvokeAgentRuntimeCommand } = require('@aws-sdk/client-bedrock-agentcore');
const { GetParameterCommand, SSMClient } = require('@aws-sdk/client-ssm');

let otel = null;
try {
  otel = require('@opentelemetry/api');
} catch (err) {
  // running without OpenTelemetry (e.g. a plain local run)
}
const tracer = otel && otel.trace.getTracer('vegaseats.recommendation_svc');

const ENV_NAME = process.env.VEGASEATS_ENV || 'dev';
const LOCAL_URL = process.env.RECOMMENDER_URL || '';
// Under the Concierge's per-call limit, so the Concierge still gets an answer (or an error) in time.
const TIMEOUT_MS = 20000;
const ssm = new SSMClient({});
const agentcore = new BedrockAgentCoreClient({ maxAttempts: 1 }); // one attempt: the agent must never run twice
let recommenderArn = null;

async function getRecommenderArn() {
  if (recommenderArn === null) {
    const out = await ssm.send(new GetParameterCommand({ Name: `/vegaseats/${ENV_NAME}/agents/recommender-arn` }));
    recommenderArn = out.Parameter.Value;
  }
  return recommenderArn;
}

/**
 * The diner's session ID, as the Concierge does, so the Recommender runtime's span carries the same session.id.
 * InvokeAgentRuntime needs 33 to 256 characters.
 */
function runtimeSessionId(sessionId) {
  if (sessionId.length >= 33 && sessionId.length <= 256) return sessionId;
  return crypto.createHash('sha256').update(sessionId).digest('hex'); // deterministic, 64 characters
}

async function call(payload) {
  const abortSignal = AbortSignal.timeout(TIMEOUT_MS);
  if (LOCAL_URL) {
    const response = await fetch(LOCAL_URL, {
      method: 'POST',
      headers: { 'content-type': 'application/json', accept: 'application/json' },
      body: JSON.stringify(payload),
      signal: abortSignal,
    });
    if (!response.ok) throw new Error(`Recommender returned ${response.status}`);
    return response.json();
  }
  const input = {
    agentRuntimeArn: await getRecommenderArn(),
    runtimeSessionId: runtimeSessionId(payload.sessionId),
    contentType: 'application/json',
    accept: 'application/json',
    payload: Buffer.from(JSON.stringify(payload)),
  };
  const response = await agentcore.send(new InvokeAgentRuntimeCommand(input), { abortSignal });
  return JSON.parse(await response.response.transformToString());
}

/** The current context with the diner's user and session IDs in baggage, which goes out with the AgentCore call. */
function withRequestBaggage(payload) {
  let bag = otel.propagation.getBaggage(otel.context.active()) || otel.propagation.createBaggage();
  if (payload.userId) bag = bag.setEntry('user.id', { value: String(payload.userId) });
  if (payload.sessionId) bag = bag.setEntry('session.id', { value: String(payload.sessionId) });
  return otel.propagation.setBaggage(otel.context.active(), bag);
}

/**
 * Invoke the Recommender and return its {picks, pitch, error}; throws on transport errors. The `invoke recommender`
 * span is INTERNAL: the SDK's CLIENT span under it already draws the service-map edge. Baggage carries the diner's
 * IDs, so the Recommender runtime's span gets them, as the Concierge's sub-agent calls do.
 */
async function recommend(payload) {
  if (!tracer) return call(payload);
  const options = { kind: otel.SpanKind.INTERNAL };
  return tracer.startActiveSpan('invoke recommender', options, withRequestBaggage(payload), async (span) => {
    try {
      return await call(payload);
    } catch (err) {
      span.recordException(err);
      span.setStatus({ code: otel.SpanStatusCode.ERROR });
      throw err;
    } finally {
      span.end();
    }
  });
}

module.exports = { recommend, runtimeSessionId };
