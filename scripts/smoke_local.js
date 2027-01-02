'use strict';
// Local smoke checks for both API handlers using fake req/res and a fake model.
const tagHandler = require('../web/api/tag');
const planHandler = require('../web/api/plan');

const ENV = { GROQ_API_KEY: 'fake-key', GROQ_MODELS: 'model-a, model-b', GEMINI_API_KEY: 'gem-key', GEMINI_MODEL: 'gem-1' };
const err = (status, body, retryAfter = null) => ({
  ok: false, status,
  headers: { get: (k) => (k.toLowerCase() === 'retry-after' ? retryAfter : null) },
  text: async () => body,
});
const ok = (obj) => ({
  ok: true, status: 200, headers: { get: () => null },
  json: async () => ({ choices: [{ message: { content: JSON.stringify(obj) } }] }),
});
const validTag = {
  relevant: true, group_type: 'trip_friends', group_size: 'not_stated', amount_hint: 'not_stated',
  speaker_role: 'not_stated', stage: 'not_stated', settle_method: 'not_stated', speed_signal: 'not_stated',
  app_mentioned: ['none'], trust_issue: 'none', messaged_group_outside_app: 'not_stated', tone: 'neutral',
  themes: [{ theme_id: 'cant_find_split', quote: 'split the bill', confidence: 1 }],
  expectation_text: null, unmet_need: null, rationale: 'r',
};
const validPlan = {
  is_expense: true, people: ['Me', 'Asha', 'Ravi'],
  items: [{
    description: 'Dinner', amount_inr: 2400, paid_by: 'Me',
    shared_by: ['Me', 'Asha', 'Ravi'], shared_basis: 'stated', split_type: 'equal',
    custom_shares: null, quote: 'I paid ₹2,400 for dinner for Me, Asha and Ravi', confidence: 1,
  }],
  ambiguities: [],
};

function makeReq(body) {
  return {
    method: 'POST', headers: {}, socket: { remoteAddress: '127.0.0.1' },
    async *[Symbol.asyncIterator]() { yield Buffer.from(typeof body === 'string' ? body : JSON.stringify(body)); },
  };
}
function makeRes() {
  return { statusCode: 0, setHeader() {}, end(s) { this.body = s || ''; }, json() { return JSON.parse(this.body); } };
}
async function call(handler, body, options = {}) {
  const h = options.create ? options.create() : handler;
  const res = makeRes();
  await h(makeReq(body), res);
  return res;
}

async function main() {
  const results = [];

  // 1. not_configured (no env vars)
  {
    const rTag = await call(tagHandler, { items: [{ text: 'split the bill' }] },
      { create: () => tagHandler.createHandler({ env: {} }) });
    const rPlan = await call(planHandler, { text: 'I paid 2400 for dinner' },
      { create: () => planHandler.createHandler({ env: {} }) });
    results.push(['not_configured', rTag.json().error === 'not_configured' && rPlan.json().error === 'not_configured']);
  }

  // 2. too_long
  {
    const rTag = await call(tagHandler, { items: [{ text: 'x'.repeat(2001) }] },
      { create: () => tagHandler.createHandler({ env: ENV, rateLimit: () => true }) });
    const rPlan = await call(planHandler, { text: 'x'.repeat(3001) },
      { create: () => planHandler.createHandler({ env: ENV, rateLimit: () => true }) });
    results.push(['too_long', rTag.json().error === 'too_long' && rPlan.json().error === 'too_long']);
  }

  // 3. bad_shape
  {
    const rTag = await call(tagHandler, '{not json',
      { create: () => tagHandler.createHandler({ env: ENV, rateLimit: () => true }) });
    const rPlan = await call(planHandler, { nope: 1 },
      { create: () => planHandler.createHandler({ env: ENV, rateLimit: () => true }) });
    results.push(['bad_shape', rTag.json().error === 'bad_shape' && rPlan.json().error === 'bad_shape']);
  }

  // 4. pii_masked_before_model_call
  {
    let tagPrompt = ''; let planPrompt = '';
    const tag = tagHandler.createHandler({
      env: ENV, rateLimit: () => true,
      fetchImpl: async (url, init) => { tagPrompt = JSON.parse(init.body).messages[1].content; return ok(validTag); },
    });
    const plan = planHandler.createHandler({
      env: ENV, rateLimit: () => true,
      callModel: async ({ userPrompt }) => { planPrompt = userPrompt; return { data: validPlan, model_used: 'model-a' }; },
    });
    const rTag = await call(null, { items: [{ text: 'split the bill, call 9876543210 or a@b.com' }] }, { create: () => tag });
    const rPlan = await call(null, { text: 'I paid ₹2,400 for dinner for Me, Asha and Ravi. Call 9876543210' }, { create: () => plan });
    const bothMasked = tagPrompt.includes('[PHONE]') && tagPrompt.includes('[EMAIL]')
      && !tagPrompt.includes('9876543210') && !tagPrompt.includes('a@b.com')
      && planPrompt.includes('[PHONE]') && !planPrompt.includes('9876543210');
    results.push(['pii_masked_before_model_call', Boolean(rTag.json().ok && rPlan.json().ok && bothMasked)]);
  }

  // 5. quota_fallback_to_next_model
  {
    const seen = [];
    const fetchImpl = async (url, init) => {
      const model = JSON.parse(init.body).model;
      seen.push(model);
      if (model === 'model-a') return err(429, '{"error":{"message":"10000 tokens per day (RPD)"}}', '86400');
      if (model === 'model-b') return err(403, '{"error":{"message":"model_permission_blocked_org"}}');
      return ok(validTag);
    };
    const tag = tagHandler.createHandler({ env: ENV, rateLimit: () => true, fetchImpl });
    const r = await call(null, { items: [{ text: 'split the bill' }] }, { create: () => tag });
    results.push(['quota_fallback_to_next_model',
      Boolean(r.json().ok && r.json().model_used === 'gem-1' && seen.join(',') === 'model-a,model-b,gem-1')]);
  }

  let passed = 0;
  for (const [name, okFlag] of results) {
    console.log(`${okFlag ? 'PASS' : 'FAIL'} ${name}`);
    if (okFlag) passed += 1;
  }
  console.log(`SMOKE: ${passed}/5 passed`);
  if (passed !== 5) process.exitCode = 1;
}

main().catch((e) => { console.error('SMOKE FAIL:', e.message); process.exitCode = 1; });
