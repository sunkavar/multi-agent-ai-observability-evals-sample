'use strict';
const Fastify = require('fastify');
const { addRequestContext } = require('./context');
const db = require('./db');
const recommender = require('./recommender');

const PORT = Number(process.env.PORT || 8080);

const pickSchema = {
  type: 'object',
  required: ['place_id', 'name', 'rank', 'score', 'pitch'],
  properties: {
    place_id: { type: 'string', minLength: 1, maxLength: 200 },
    name: { type: 'string', minLength: 1, maxLength: 200 },
    rank: { type: 'integer', minimum: 1, maximum: 1000 },
    score: { type: 'number' },
    pitch: { type: 'string', maxLength: 4000 },
  },
};

const saveSchema = {
  body: {
    type: 'object',
    required: ['userId', 'sessionId', 'picks'],
    properties: {
      userId: { type: 'string', minLength: 1, maxLength: 200 },
      sessionId: { type: 'string', minLength: 1, maxLength: 200 },
      picks: { type: 'array', minItems: 1, maxItems: 20, items: pickSchema },
    },
  },
};

const listSchema = {
  querystring: {
    type: 'object',
    required: ['userId'],
    properties: {
      userId: { type: 'string', minLength: 1, maxLength: 200 },
      // Query strings are text and the validator doesn't convert types (see build), so limit is checked as digits.
      limit: { type: 'string', pattern: '^(?:[1-9]|[1-4][0-9]|50)$', default: '10' },
    },
  },
};

// The Concierge's Recommender payload: the kept places to rank plus the craving and this turn's refinements. Extra
// fields pass through to the agent unchanged.
const recommendSchema = {
  body: {
    type: 'object',
    required: ['userId', 'sessionId', 'craving', 'kept'],
    properties: {
      userId: { type: 'string', minLength: 1, maxLength: 200 },
      sessionId: { type: 'string', minLength: 1, maxLength: 200 },
      craving: { type: 'object' },
      kept: {
        type: 'array',
        minItems: 1,
        maxItems: 30,
        items: {
          type: 'object',
          required: ['place_id', 'name'],
          properties: { place_id: { type: 'string', minLength: 1 }, name: { type: 'string', minLength: 1 } },
        },
      },
    },
  },
};
const MAX_PICKS = 3;
// How long /recommendations waits for the save; a save waiting on a resuming Aurora finishes in the background.
const SAVE_WAIT_MS = 5000;

/** The agent's picks limited to the kept places, without repeats, ranked 1..n; null when it gave none or no pitch. */
function validPicks(result, kept) {
  const names = new Map(kept.map((k) => [k.place_id, k.name]));
  const seen = new Set();
  const picks = (Array.isArray(result && result.picks) ? result.picks : [])
    .filter((p) => p && names.has(p.place_id) && !seen.has(p.place_id) && seen.add(p.place_id))
    .slice(0, MAX_PICKS)
    .map((p, i) => ({ place_id: p.place_id, name: names.get(p.place_id), rank: i + 1,
      score: typeof p.score === 'number' ? p.score : 0 }));
  const pitch = typeof (result && result.pitch) === 'string' ? result.pitch.trim() : '';
  return picks.length && pitch ? { picks, pitch } : null;
}

function build() {
  // Fastify's validator coerces types by default; off, so a wrong type is a 400.
  const app = Fastify({ logger: true, ajv: { customOptions: { coerceTypes: false } } });
  app.addHook('onRequest', addRequestContext);
  // An idle connection Aurora drops when it pauses: log it (db.js already keeps it from crashing the process).
  db.pool.on('error', (err) => app.log.warn({ err }, 'idle database connection closed'));

  app.setErrorHandler((err, request, reply) => {
    if (err.validation || (err.statusCode >= 400 && err.statusCode < 500)) {
      return reply.code(err.statusCode || 400).send({ error: err.message }); // e.g. 400, 413, 415
    }
    if (db.isNotReady(err)) {
      request.log.warn({ err }, 'database not ready');
      return reply
        .code(503)
        .header('Retry-After', '15')
        .send({ error: 'The database is not ready yet (it may be resuming from a pause); retry in about 15 seconds.' });
    }
    request.log.error({ err }, 'request failed');
    return reply.code(err.statusCode && err.statusCode < 500 ? err.statusCode : 500).send({ error: 'internal error' });
  });

  // Not behind the database, so the task stays healthy while Aurora is paused.
  app.get('/picks/health', async () => ({ status: 'ok' }));

  app.post('/picks', { schema: saveSchema }, async (request) => {
    const { userId, sessionId, picks } = request.body;
    return { saved: await db.savePicks(userId, sessionId, picks) };
  });

  // Recommend and remember: the Recommender agent ranks the kept places and writes the pitch, then the picks are saved.
  // A failed save doesn't fail the request (the picks are still returned); a failed or empty agent answer is a 502.
  app.post('/recommendations', { schema: recommendSchema }, async (request, reply) => {
    const { userId, sessionId, kept } = request.body;
    let result;
    try {
      result = await recommender.recommend(request.body);
    } catch (err) {
      request.log.error({ err }, 'recommender call failed');
      return reply.code(502).send({ picks: [], pitch: '', error: 'recommender unavailable' });
    }
    // The agent may answer with JSON null or a non-object: that's an empty answer too, so a 502, not a 500.
    const answer = result && typeof result === 'object' ? result : {};
    const valid = !answer.error && validPicks(answer, kept);
    if (!valid) {
      request.log.warn({ error: answer.error }, 'recommender gave no usable picks');
      return reply.code(502).send({ picks: [], pitch: '', error: answer.error || 'recommender gave no picks' });
    }
    const save = db.savePicks(userId, sessionId, valid.picks.map((p) => ({ ...p, pitch: valid.pitch })));
    let saved = 0;
    let timer;
    try {
      const waited = new Promise((resolve) => { timer = setTimeout(resolve, SAVE_WAIT_MS, null); });
      const result = await Promise.race([save, waited]);
      if (result === null) {
        request.log.warn('saving picks is slow (database resuming?); answering now, the save finishes in the background');
        save.catch((err) => request.log.warn({ err }, 'background save of picks failed'));
      } else {
        saved = result;
      }
    } catch (err) {
      request.log.warn({ err }, 'saving picks failed; returning them anyway');
    } finally {
      clearTimeout(timer);
    }
    return { ...valid, saved, error: null };
  });

  app.get('/picks', { schema: listSchema }, async (request) => {
    const { userId, limit } = request.query;
    return { picks: await db.listPicks(userId, Number(limit)) };
  });

  return app;
}

const app = build();
app.listen({ host: '0.0.0.0', port: PORT }).then(() => {
  // Create the tables in the background; if the database is paused this fails and the first request retries.
  db.ensureSchema().catch((err) => app.log.warn({ err }, 'schema not created yet; will retry on first request'));
}).catch((err) => {
  app.log.error(err);
  process.exit(1);
});

for (const signal of ['SIGTERM', 'SIGINT']) {
  process.on(signal, () => app.close().then(() => db.pool.end()).finally(() => process.exit(0)));
}
