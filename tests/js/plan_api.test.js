'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { createHandler, BUSY_MESSAGE } = require('../../web/api/plan');

const ENV = { GROQ_API_KEY: 'fake-key', GROQ_MODELS: 'model-a, model-b', GEMINI_API_KEY: 'gem-key', GEMINI_MODEL: 'gem-1' };
const TEXT = 'I paid ₹3,200 for the cab for all four of us (Asha, Me, Ravi, Neel). Asha paid 1.2k for tickets, Neel did not come.';

function makeReq(body, ip = '127.0.0.1') {
  return {
    method: 'POST',
    headers: { 'x-forwarded-for': ip },
    socket: { remoteAddress: ip },
    async *[Symbol.asyncIterator]() { yield Buffer.from(JSON.stringify(body)); },
  };
}
function makeRes() {
  return {
    statusCode: 0, headers: {}, body: '',
    setHeader(k, v) { this.headers[k] = v; },
    end(s) { this.body = s || ''; },
    json() { return JSON.parse(this.body); },
  };
}
const ok = (obj) => ({
  ok: true, status: 200, headers: { get: () => null },
  json: async () => ({ choices: [{ message: { content: JSON.stringify(obj) } }] }),
});
const err = (status, body, retryAfter = null) => ({
  ok: false, status,
  headers: { get: (k) => (k.toLowerCase() === 'retry-after' ? retryAfter : null) },
  text: async () => body,
});

function validParsed() {
  return {
    is_expense: true,
    people: ['Asha', 'Me', 'Ravi', 'Neel'],
    items: [
      {
        description: 'Cab', amount_inr: 3200, paid_by: 'Me',
        shared_by: ['Asha', 'Me', 'Ravi', 'Neel'], shared_basis: 'stated',
        split_type: 'equal', custom_shares: null,
        quote: 'I paid ₹3,200 for the cab for all four of us (Asha, Me, Ravi, Neel)', confidence: 1,
      },
      {
        description: 'Tickets', amount_inr: 1200, paid_by: 'Asha',
        shared_by: ['Asha', 'Me', 'Ravi'], shared_basis: 'stated',
        split_type: 'equal', custom_shares: null,
        quote: 'Asha paid 1.2k for tickets, Neel did not come', confidence: 1,
      },
    ],
    ambiguities: [{ item_index: null, question: 'Was anyone else on the cab?' }],
  };
}

test('plan handler masks PII before model call, computes balances and returns checks', async () => {
  let seenPrompt = '';
  const fetchImpl = async (url, init) => {
    seenPrompt = JSON.parse(init.body).messages[1].content;
    return ok(validParsed());
  };
  const handler = createHandler({ env: ENV, fetchImpl });
  const res = makeRes();
  await handler(makeReq({ text: TEXT + ' Call 9876543210 or a@b.com', today_ist: '2027-01-05' }), res);
  assert.equal(res.statusCode, 200);
  const body = res.json();
  assert.equal(body.ok, true);
  assert.equal(body.checks.balances_sum_zero, true);
  assert.equal(body.checks.quotes_verified, true);
  assert.equal(body.checks.amounts_verified, true);
  assert.equal(body.plan.total_inr, 4400);
  assert.equal(body.plan.needs_check.length, 1);
  assert.ok(body.plan.note.includes('If any line looks wrong, please say so before the settle-by date.'));
  assert.ok(seenPrompt.includes('[PHONE]') && seenPrompt.includes('[EMAIL]'));
  assert.ok(!seenPrompt.includes('9876543210') && !seenPrompt.includes('a@b.com'));
  assert.equal(body.model_used, 'model-a');
});

test('friendly errors: not_configured, empty_input, too_long, bad_shape, not_an_expense, busy', async () => {
  const fetchImpl = async () => ok(validParsed());
  const unconf = createHandler({ env: {}, fetchImpl });
  const r0 = makeRes();
  await unconf(makeReq({ text: TEXT }), r0);
  assert.equal(r0.json().error, 'not_configured');

  const handler = createHandler({ env: ENV, fetchImpl });
  const cases = [
    [{ text: '   ' }, 'empty_input'],
    [{ text: 'x'.repeat(3001) }, 'too_long'],
    [{ nope: 1 }, 'bad_shape'],
    [{ text: TEXT, payday_day: 40 }, 'bad_shape'],
  ];
  for (const [b, code] of cases) {
    const r = makeRes();
    await handler(makeReq(b), r);
    assert.equal(r.json().error, code);
  }
  const nonExpense = createHandler({ env: ENV, fetchImpl: async () => ok({ ...validParsed(), is_expense: false, people: [], items: [], ambiguities: [] }) });
  const r1 = makeRes();
  await nonExpense(makeReq({ text: 'What is the weather today?' }), r1);
  assert.equal(r1.json().error, 'not_an_expense');

  const busy = createHandler({ env: ENV, fetchImpl: async (url, init) => {
    const model = JSON.parse(init.body).model;
    if (model === 'model-a') return err(403, '{"error":{"message":"model_permission_blocked_org"}}');
    if (model === 'model-b') return err(429, '{"error":{"message":"10000 tokens per day (RPD)"}}', '86400');
    return err(429, '{"error":{"message":"10000 tokens per day (RPD)"}}', '86400');
  } });
  const r2 = makeRes();
  await busy(makeReq({ text: TEXT }), r2);
  assert.equal(r2.statusCode, 429);
  assert.equal(r2.json().error, 'busy');
  assert.equal(r2.json().message, BUSY_MESSAGE);
  assert.ok(!JSON.stringify(r2.json()).includes('fake-key'));
});

test('quota fallback to next model succeeds when Gemini answers', async () => {
  const models = [];
  const fetchImpl = async (url, init) => {
    const model = JSON.parse(init.body).model;
    models.push(model);
    if (model === 'model-a') return err(429, '{"error":{"message":"10000 tokens per day (RPD)"}}', '86400');
    if (model === 'model-b') return err(403, '{"error":{"message":"model_permission_blocked_org"}}');
    return ok(validParsed());
  };
  const handler = createHandler({ env: ENV, fetchImpl });
  const res = makeRes();
  await handler(makeReq({ text: TEXT }), res);
  assert.equal(res.statusCode, 200);
  assert.equal(res.json().model_used, 'gem-1');
  assert.deepEqual(models, ['model-a', 'model-b', 'gem-1']);
});
