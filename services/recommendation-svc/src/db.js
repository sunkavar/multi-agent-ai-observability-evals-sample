'use strict';
const fs = require('fs');
const { Pool } = require('pg');

// The first query after Aurora has paused (scale to zero) waits for the cluster to resume: 15 s or more.
const CONNECTION_TIMEOUT_MS = 30000;

const pool = new Pool({
  host: process.env.DB_HOST || 'localhost',
  port: Number(process.env.DB_PORT || 5432),
  database: process.env.DB_NAME || 'vegaseats',
  user: process.env.DB_USER || 'vegaseats',
  password: process.env.DB_PASSWORD || '',
  // With DB_SSL=true the connection uses TLS and verifies Aurora's certificate against the RDS CA bundle baked into the image.
  ssl:
    process.env.DB_SSL === 'true'
      ? { ca: fs.readFileSync(process.env.DB_SSL_CA || '/etc/ssl/rds-global-bundle.pem'), rejectUnauthorized: true }
      : false,
  max: 5,
  connectionTimeoutMillis: CONNECTION_TIMEOUT_MS,
});
// A dropped idle connection (Aurora pausing) must not crash the process; server.js also logs it.
pool.on('error', () => {});

const SCHEMA = [
  `CREATE TABLE IF NOT EXISTS sessions (
     session_id text PRIMARY KEY,
     user_id    text NOT NULL,
     created_at timestamptz NOT NULL DEFAULT now()
   )`,
  `CREATE TABLE IF NOT EXISTS picks (
     id         bigserial PRIMARY KEY,
     session_id text NOT NULL REFERENCES sessions (session_id),
     user_id    text NOT NULL,
     place_id   text NOT NULL,
     name       text NOT NULL,
     rank       int NOT NULL,
     score      real NOT NULL,
     pitch      text NOT NULL,
     created_at timestamptz NOT NULL DEFAULT now()
   )`,
  'CREATE INDEX IF NOT EXISTS picks_user_created_idx ON picks (user_id, created_at DESC)',
];

let schemaReady = null;

/** Creates the tables once. A failure is not cached, so the next request retries (the database may be resuming). */
function ensureSchema() {
  if (!schemaReady) {
    schemaReady = (async () => {
      // One transaction under an advisory lock, so several tasks starting at once don't race on the catalog.
      const client = await pool.connect();
      try {
        await client.query('BEGIN');
        await client.query("SELECT pg_advisory_xact_lock(hashtext('vegaseats-schema'))");
        for (const statement of SCHEMA) await client.query(statement);
        await client.query('COMMIT');
      } catch (err) {
        await client.query('ROLLBACK').catch(() => {});
        throw err;
      } finally {
        client.release();
      }
    })().catch((err) => {
      schemaReady = null;
      throw err;
    });
  }
  return schemaReady;
}

/** Upserts the session and inserts the picks in one transaction. Returns the number of picks saved. */
async function savePicks(userId, sessionId, picks) {
  await ensureSchema();
  const client = await pool.connect();
  try {
    await client.query('BEGIN');
    await client.query(
      `INSERT INTO sessions (session_id, user_id) VALUES ($1, $2)
       ON CONFLICT (session_id) DO UPDATE SET user_id = EXCLUDED.user_id`,
      [sessionId, userId],
    );
    const values = [];
    const rows = picks.map((p, i) => {
      values.push(sessionId, userId, p.place_id, p.name, p.rank, p.score, p.pitch);
      const o = i * 7;
      return `($${o + 1}, $${o + 2}, $${o + 3}, $${o + 4}, $${o + 5}, $${o + 6}, $${o + 7})`;
    });
    const result = await client.query(
      `INSERT INTO picks (session_id, user_id, place_id, name, rank, score, pitch) VALUES ${rows.join(', ')}`,
      values,
    );
    await client.query('COMMIT');
    return result.rowCount;
  } catch (err) {
    await client.query('ROLLBACK').catch(() => {});
    throw err;
  } finally {
    client.release();
  }
}

/** A user's picks, newest first (rank order within one recommendation). */
async function listPicks(userId, limit) {
  await ensureSchema();
  const result = await pool.query(
    `SELECT session_id, place_id, name, rank, score, pitch, created_at
       FROM picks WHERE user_id = $1
      ORDER BY created_at DESC, rank ASC
      LIMIT $2`,
    [userId, limit],
  );
  return result.rows;
}

const NETWORK_ERRORS = new Set(['ECONNREFUSED', 'ECONNRESET', 'ETIMEDOUT', 'ENOTFOUND', 'EAI_AGAIN', 'EPIPE']);

/** True when the failure means the database can't be reached yet (paused, resuming, starting up). */
function isNotReady(err) {
  if (!err) return false;
  if (NETWORK_ERRORS.has(err.code)) return true;
  // SQLSTATE classes 08 (connection exception), 53 (insufficient resources), 57 (operator intervention, e.g. starting up)
  if (typeof err.code === 'string' && /^(08|53|57)/.test(err.code)) return true;
  return /timeout|terminated|ECONN/i.test(err.message || '');
}

module.exports = { savePicks, listPicks, ensureSchema, isNotReady, pool };
