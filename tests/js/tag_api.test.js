'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { createHandler } = require('../../web/api/tag');
const { buildChain, isPerDayQuota, isPermissionBlocked } = require('../../web/lib/model_chain');

const ENV = { GROQ_API_KEY: 'fake-key', GROQ_MODELS: 'model-a, model-b', GEMINI_API_KEY: 'gem-key', GEMINI_MODEL: 'gem-1' };

function makeReq(body, ip = '127.0.0.1') {
  return {
    method: 'POST',
    headers: { 'x-forwarded-for': ip },
    socket: { remoteAddress: ip },
    async *[Symbol.asyncIterator]() { yield Buffer.from(JSON.stringify(body)); },
  };
}

function makeRes() {
  const res = {
    statusCode: 0,
    headers: {},
    body: '',
    setHeader(k, v) { this.headers[k] = v; },
    end(s) { this.body = s || ''; },
    json() { return JSON.parse(this.body); },
  };
  return res;
}

function makeFetch(reply) {
  let calls = 0;
  const seen = [];
  const fetchImpl = async (url, init) => {
    calls += 1;
    const parsed = JSON.parse(init.body);
    seen.push({ model: parsed.model, prompt: parsed.messages[1].content });
    return reply(calls, parsed, url, init);
  };
  return { fetchImpl, seen, count: () => calls };
}

const ok = (text) => ({
  ok: true,
  status: 200,
  headers: { get: () => null },
  json: async () => ({ choices: [{ message: { content: text } }] }),
});

const err = (status, body, retryAfter = null) => ({
  ok: false,
  status,
  headers: { get: (k) => (k.toLowerCase() === 'retry-after' ? retryAfter : null) },
  text: async () => body,
});

function validTag() {
  return {
    relevant: true,
    group_type: 'trip_friends',
    group_size: 'not_stated',
    amount_hint: 'not_stated',
    speaker_role: 'not_stated',
    stage: 'not_stated',
    settle_method: 'not_stated',
    speed_signal: 'not_stated',
    app_mentioned: ['none'],
    trust_issue: 'none',
    messaged_group_outside_app: 'not_stated',
    tone: 'neutral',
    themes: [{ theme_id: 'cant_find_split', quote: 'split the bill', confidence: 1 }],
    expectation_text: null,
    unmet_need: null,
    rationale: 'r',
  };
}

test('model chain order Groq models then Gemini', () => {
  const chain = buildChain(ENV);
  assert.deepEqual(chain.map((c) => [c.provider, c.model]), [
    ['groq', 'model-a'], ['groq', 'model-b'], ['gemini', 'gem-1'],
  ]);
  assert.equal(isPerDayQuota(429, '86400', 'rate limit reached, 10000 tokens per day (RPD)'), true);
  assert.equal(isPerDayQuota(429, '121', 'too many requests'), true);
  assert.equal(isPerDayQuota(429, '1', 'per minute'), false);
  assert.equal(isPermissionBlocked(403, '{"error":"model_permission_blocked_org"}'), true);
});

test('masks PII before model call and verifies quotes', async () => {
  const { fetchImpl, seen } = makeFetch(() => ok(JSON.stringify(validTag())));
  const handler = createHandler({ env: ENV, fetchImpl });
  const res = makeRes();
  await handler(makeReq({ items: [{ text: 'We split the bill; call 9876543210 or mail a@b.com' }] }), res);
  assert.equal(res.statusCode, 200);
  const body = res.json();
  assert.equal(body.ok, true);
  assert.equal(body.results.length, 1);
  assert.equal(body.results[0].dropped_quotes.count, 0);
  assert.equal(body.model_used, 'model-a');
  const prompt = seen[0].prompt;
  assert.ok(prompt.includes('[PHONE]') && prompt.includes('[EMAIL]'));
  assert.ok(!prompt.includes('9876543210') && !prompt.includes('a@b.com'));
});

test('invented quote is dropped from returned tag', async () => {
  const fake = validTag();
  fake.themes = [{ theme_id: 'cant_find_split', quote: 'the app never reminds anyone', confidence: 1 }];
  const { fetchImpl } = makeFetch(() => ok(JSON.stringify(fake)));
  const handler = createHandler({ env: ENV, fetchImpl });
  const res = makeRes();
  await handler(makeReq({ items: [{ text: 'We split the bill on the trip.' }] }), res);
  assert.equal(res.statusCode, 200);
  assert.equal(res.json().results[0].tag.themes.length, 0);
  assert.equal(res.json().results[0].dropped_quotes.count, 1);
});

test('403 permission blocked and per-day 429 fall through to next model', async () => {
  const { fetchImpl, seen } = makeFetch((n) => {
    if (n === 1) return err(403, '{"error":{"message":"model_permission_blocked_org"}}');
    if (n === 2) return err(429, '{"error":{"message":"10000 tokens per day (RPD)"}}', '86400');
    return ok(JSON.stringify(validTag()));
  });
  const handler = createHandler({ env: ENV, fetchImpl });
  const res = makeRes();
  await handler(makeReq({ items: [{ text: 'split the bill' }] }), res);
  assert.equal(res.statusCode, 200);
  assert.deepEqual(seen.map((s) => s.model), ['model-a', 'model-b', 'gem-1']);
});

test('invalid JSON retries then succeeds on second attempt', async () => {
  const { fetchImpl, count } = makeFetch((n) => n === 1 ? ok('<think>thinking</think>no json') : ok('<think>x</think>' + JSON.stringify(validTag())));
  const handler = createHandler({ env: ENV, fetchImpl });
  const res = makeRes();
  await handler(makeReq({ items: [{ text: 'split the bill' }] }), res);
  assert.equal(res.statusCode, 200);
  assert.equal(count(), 2);
});

test('busy / quota error gives friendly 429 message before and during calls', async () => {
  const { fetchImpl } = makeFetch(() => err(429, '{"error":{"message":"10000 tokens per day (RPD)"}}', '86400'));
  const handler = createHandler({ env: ENV, fetchImpl });
  const res = makeRes();
  await handler(makeReq({ items: [{ text: 'split the bill' }] }), res);
  assert.equal(res.statusCode, 429);
  assert.equal(res.json().error, 'busy');
  assert.match(res.json().message, /free AI capacity/);
});

test('validation: shape, too many items, long item, rate limit, not configured', async () => {
  const { fetchImpl } = makeFetch(() => ok(JSON.stringify(validTag())));
  const handler = createHandler({ env: ENV, fetchImpl });
  const badBodies = [
    { items: 'nope' },
    { items: [] },
    { items: Array.from({ length: 6 }, () => ({ text: 'x' })) },
    { items: [{ text: 'x'.repeat(2001) }] },
    { items: Array.from({ length: 5 }, () => ({ text: 'x'.repeat(2500) })) },
  ];
  for (const b of badBodies) {
    const res = makeRes();
    await handler(makeReq(b), res);
    assert.equal(res.statusCode, 400, JSON.stringify(b).slice(0, 60));
  }
  const unconf = createHandler({ env: {}, fetchImpl });
  const r1 = makeRes();
  await unconf(makeReq({ items: [{ text: 'hi' }] }), r1);
  assert.equal(r1.statusCode, 503);
  assert.equal(r1.json().error, 'not_configured');

  let t = 0;
  let n = 0;
  const limited = createHandler({ env: ENV, fetchImpl, now: () => t, rateLimit: () => ++n <= 1 });
  const r2 = makeRes();
  await limited(makeReq({ items: [{ text: 'hi' }] }), r2);
  assert.equal(r2.statusCode, 200);
  const r3 = makeRes();
  await limited(makeReq({ items: [{ text: 'hi' }] }), r3);
  assert.equal(r3.statusCode, 429);
});
