'use strict';

const crypto = require('node:crypto');
const { maskText } = require('../lib/text_utils');
const { buildChain, callModelChain, QuotaBusyError } = require('../lib/model_chain');
const { SYSTEM_PROMPT, SCHEMA, buildUserPrompt } = require('../lib/plan_prompt');
const { validate, extractJson } = require('../lib/validate');
const { buildPlan } = require('../lib/plan_core');

const MAX_INPUT_CHARS = 3000;
const MAX_BODY_BYTES = 32768;
const RATE_WINDOW_MS = 5 * 60 * 1000;
const RATE_MAX = 20;
const BUSY_MESSAGE = 'The free AI capacity is used up right now. Try an example below or come back later.';

function send(res, status, payload) {
  res.statusCode = status;
  res.setHeader('Content-Type', 'application/json; charset=utf-8');
  res.end(JSON.stringify(payload));
}

async function readBody(req, maxBytes = MAX_BODY_BYTES) {
  if (req.body !== undefined && req.body !== null) {
    return typeof req.body === 'object' ? JSON.stringify(req.body) : String(req.body);
  }
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > maxBytes) {
      const err = new Error('too_long');
      err.code = 'too_long';
      throw err;
    }
    chunks.push(typeof chunk === 'string' ? Buffer.from(chunk) : chunk);
  }
  return Buffer.concat(chunks).toString('utf8');
}

function createRateLimiter(now = () => Date.now()) {
  const hits = new Map();
  return function check(ip) {
    const key = crypto.createHash('sha256').update(String(ip || 'unknown')).digest('hex').slice(0, 24);
    const t = now();
    const entry = hits.get(key);
    if (!entry || t - entry.start > RATE_WINDOW_MS) {
      hits.set(key, { start: t, count: 1 });
      return true;
    }
    entry.count += 1;
    return entry.count <= RATE_MAX;
  };
}

function clientIp(req) {
  const fwd = req.headers && (req.headers['x-forwarded-for'] || '');
  if (typeof fwd === 'string' && fwd) return fwd.split(',')[0].trim();
  return (req.socket && req.socket.remoteAddress) || 'unknown';
}

function createHandler(options = {}) {
  const env = options.env || process.env;
  const fetchImpl = options.fetchImpl;
  const now = options.now || (() => Date.now());
  const checkRate = options.rateLimit || createRateLimiter(now);
  const callModel = options.callModel || callModelChain;

  return async function handler(req, res) {
    if (req.method === 'OPTIONS') { res.statusCode = 204; res.end(); return; }
    if (req.method !== 'POST') {
      send(res, 405, { ok: false, error: 'bad_shape', message: 'Send a POST request with JSON.' });
      return;
    }
    if (buildChain(env).length === 0) {
      send(res, 503, { ok: false, error: 'not_configured', message: 'The test box is not configured on the server yet.' });
      return;
    }
    if (!checkRate(clientIp(req))) {
      send(res, 429, { ok: false, error: 'busy', message: BUSY_MESSAGE });
      return;
    }

    let body;
    try {
      body = JSON.parse(await readBody(req));
    } catch (e) {
      send(res, 400, { ok: false, error: e.code === 'too_long' ? 'too_long' : 'bad_shape', message: 'Send valid JSON with a text string.' });
      return;
    }
    const text = body && body.text;
    if (typeof text !== 'string') {
      send(res, 400, { ok: false, error: 'bad_shape', message: 'Send valid JSON with a text string.' });
      return;
    }
    if (!text.trim()) {
      send(res, 400, { ok: false, error: 'empty_input', message: 'Paste your messy expense notes first.' });
      return;
    }
    if (text.length > MAX_INPUT_CHARS) {
      send(res, 400, { ok: false, error: 'too_long', message: `Please keep the notes under ${MAX_INPUT_CHARS} characters.` });
      return;
    }
    const paydayDay = body.payday_day === undefined || body.payday_day === null || body.payday_day === ''
      ? null : Number(body.payday_day);
    if (paydayDay !== null && (!Number.isInteger(paydayDay) || paydayDay < 1 || paydayDay > 31)) {
      send(res, 400, { ok: false, error: 'bad_shape', message: 'Payday must be a day of the month from 1 to 31.' });
      return;
    }

    const started = now();
    // Mask PII before any model call; never log or store the input text.
    const masked = maskText(text);
    let out;
    try {
      out = await callModel({
        env,
        systemPrompt: SYSTEM_PROMPT,
        userPrompt: buildUserPrompt(masked.text),
        fetchImpl,
      });
    } catch (e) {
      const code = e instanceof QuotaBusyError || e.code === 'busy' ? 'busy' : 'busy';
      send(res, 429, { ok: false, error: code, message: BUSY_MESSAGE });
      return;
    }

    let parsed;
    try {
      parsed = out && out.data !== undefined ? out.data : extractJson(out);
    } catch (_) {
      send(res, 502, { ok: false, error: 'busy', message: BUSY_MESSAGE });
      return;
    }
    if (validate(parsed, SCHEMA).length > 0) {
      send(res, 502, { ok: false, error: 'busy', message: BUSY_MESSAGE });
      return;
    }
    if (parsed.is_expense !== true) {
      send(res, 400, { ok: false, error: 'not_an_expense', message: 'This does not look like a shared expense. Try pasting the bills or chat about who paid and who shares.' });
      return;
    }

    const built = buildPlan({ parsed, input: masked.text, todayISTDate: body.today_ist, paydayDay });
    if (!built.ok) {
      send(res, 502, { ok: false, error: 'busy', message: BUSY_MESSAGE });
      return;
    }
    send(res, 200, {
      ok: true,
      plan: built.plan,
      checks: built.checks,
      model_used: out.model_used || null,
      latency_ms: Math.max(0, now() - started),
    });
  };
}

const handler = createHandler();
module.exports = handler;
module.exports.createHandler = createHandler;
module.exports.MAX_INPUT_CHARS = MAX_INPUT_CHARS;
module.exports.BUSY_MESSAGE = BUSY_MESSAGE;
