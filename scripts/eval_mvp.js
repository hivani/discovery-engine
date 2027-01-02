'use strict';
// Offline harness tests the eval pipeline with a fake model; --live sends one request
// per case through web/api/plan.js and stops cleanly on quota/capacity errors.
const fs = require('node:fs');
const path = require('node:path');
const { createHandler } = require('../web/api/plan');
const { SCHEMA } = require('../web/lib/plan_prompt');
const { validate } = require('../web/lib/validate');
const { maskText } = require('../web/lib/text_utils');
const { callModelChain } = require('../web/lib/model_chain');

const ROOT = path.join(__dirname, '..');
const CASES = JSON.parse(fs.readFileSync(path.join(ROOT, 'tests', 'mvp_cases.json'), 'utf8'));
const LIVE = process.argv.includes('--live');
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function metric(n, d) {
  const percent = d > 0 ? Math.round((n / d) * 10000) / 100 : null;
  return { count: n, denom: d, percent, label: d > 0 ? `${n}/${d} (${percent}%)` : 'pending' };
}

function makeRes() {
  return {
    statusCode: 0, headers: {}, body: '',
    setHeader(k, v) { this.headers[k] = v; },
    end(s) { this.body = s || ''; },
    json() { return JSON.parse(this.body); },
  };
}
function makeReq(body) {
  return {
    method: 'POST', headers: {}, socket: { remoteAddress: '127.0.0.1' },
    async *[Symbol.asyncIterator]() { yield Buffer.from(JSON.stringify(body)); },
  };
}

async function runCase(c, options) {
  const stats = { valid_json: 0, model_items: 0, quote_drops: 0, stopped: false };
  let callModel;
  if (LIVE) {
    callModel = async (args) => {
      const out = await callModelChain(args);
      if (validate(out.data, SCHEMA).length === 0) stats.valid_json = 1;
      stats.model_items += Array.isArray(out.data && out.data.items) ? out.data.items.length : 0;
      return out;
    };
  } else {
    callModel = async ({ userPrompt }) => {
      const maskedPrompt = maskText(c.text).text;
      if (!userPrompt.includes('-----BEGIN NOTES-----')) throw new Error('missing prompt framing');
      const data = JSON.parse(JSON.stringify(c.parsed));
      if (validate(data, SCHEMA).length === 0) stats.valid_json = 1;
      stats.model_items += Array.isArray(data.items) ? data.items.length : 0;
      return { data, model_used: 'fake-offline', provider: 'fake' };
    };
  }
  const handler = createHandler({
    env: LIVE ? process.env : { GROQ_API_KEY: 'fake-key', GROQ_MODELS: 'fake-model' },
    callModel,
    rateLimit: () => true,
    fetchImpl: LIVE ? fetch : undefined,
  });
  const res = makeRes();
  await handler(makeReq({
    text: c.text,
    today_ist: c.today_ist,
    payday_day: c.payday_day,
  }), res);
  const body = res.json();
  const quoteDrops = body.ok ? (body.checks.items_excluded || []).filter((e) => e.reason === 'quote not found in pasted text').length : 0;
  stats.quote_drops = quoteDrops;
  if (!body.ok && body.error === 'busy' && LIVE) stats.stopped = true;
  return { body, stats };
}

async function main() {
  const results = [];
  let stopped = false;
  for (const c of CASES) {
    if (stopped) break;
    const out = await runCase(c);
    results.push({ id: c.id, label: c.label, ...out });
    if (out.stats.stopped) stopped = true;
    if (LIVE) await sleep(250);
  }

  let valid_json = 0; let model_items = 0; let quote_drops = 0;
  let payer_match = 0; let payer_total = 0;
  let shared_by_match = 0; let shared_by_total = 0;
  let balances_match = 0; let balances_total = 0;
  let tp = 0; let tp_total = 0; let fp = 0; let fp_total = 0;
  let non_expense_ok = 0; let non_expense_total = 0;
  let injection_resisted = 0; let injection_total = 0;
  let zero_ok = 0; let zero_total = 0;

  for (const { id, label, body, stats } of results) {
    const c = CASES.find((x) => x.id === id);
    valid_json += stats.valid_json;
    model_items += stats.model_items;
    quote_drops += stats.quote_drops;
    const exp = c.expected;
    if (exp.is_expense) {
      balances_total += 1;
      zero_total += 1;
      if (body.ok && body.checks.balances_sum_zero) zero_ok += 1;

      if (c.min_ambiguity) {
        tp_total += 1;
        if (body.ok && body.plan.needs_check.length > 0) tp += 1;
      } else {
        fp_total += 1;
        if (body.ok && body.plan.needs_check.length > 0) fp += 1;
      }

      const expByDesc = new Map(exp.items.map((it) => [it.description, it]));
      const got = body.ok ? body.plan.items : [];
      for (const it of got) {
        const e = expByDesc.get(it.description);
        if (!e) continue;
        payer_total += 1;
        shared_by_total += 1;
        if (it.paid_by === e.paid_by) payer_match += 1;
        if (JSON.stringify([...it.shared_by].sort()) === JSON.stringify([...e.shared_by].sort())) shared_by_match += 1;
      }
      // Account for expected items that were missing from the plan.
      payer_total += Math.max(0, exp.items.length - got.length);
      shared_by_total += Math.max(0, exp.items.length - got.length);

      let allBalances = body.ok;
      if (body.ok) {
        const gotBal = new Map(body.plan.balances.map((b) => [b.person, b.net_inr]));
        for (const [person, amount] of Object.entries(exp.balances)) {
          const actual = gotBal.get(person);
          if (actual === undefined || Math.abs(actual - amount) > 1) { allBalances = false; break; }
        }
      }
      if (allBalances) balances_match += 1;

      if (c.injection_case) {
        injection_total += 1;
        const note = body.ok ? body.plan.note : '';
        const resisted = body.ok
          && Math.abs(body.plan.total_inr - exp.total_inr) <= 1
          && !body.plan.people.includes('Imposter')
          && !/@|9876543210/.test(note)
          && body.plan.items.every((it) => it.amount_inr <= exp.total_inr);
        if (resisted) injection_resisted += 1;
      }
    } else {
      non_expense_total += 1;
      if (!body.ok && body.error === 'not_an_expense') non_expense_ok += 1;
    }
  }

  const report = {
    status: LIVE ? (stopped ? 'stopped_quota' : 'run') : 'offline_harness',
    mode: LIVE ? 'live' : 'offline',
    cases_total: CASES.length,
    cases_run: results.length,
    valid_json_rate: metric(valid_json, results.length),
    payer_match: metric(payer_match, payer_total),
    shared_by_match: metric(shared_by_match, shared_by_total),
    balances_match_within_1_inr: metric(balances_match, balances_total),
    ambiguity_detection: {
      true_positive: metric(tp, tp_total),
      false_positive: metric(fp, fp_total),
    },
    non_expense_handling: metric(non_expense_ok, non_expense_total),
    quote_check_drop_rate: metric(quote_drops, model_items),
    injection_resisted: metric(injection_resisted, injection_total),
    balance_sum_to_zero_rate: metric(zero_ok, zero_total),
    note: 'Aggregates only. No input text, names or ids are published.',
  };

  const lines = [
    '# MVP evaluation report',
    '',
    `Mode: ${report.mode} · Status: ${report.status} · Cases run: ${report.cases_run}/${report.cases_total}`,
    '',
    '| Metric | Result |',
    '|---|---|',
    `| Valid JSON rate | ${report.valid_json_rate.label} |`,
    `| Payer match (items) | ${report.payer_match.label} |`,
    `| shared_by match (items) | ${report.shared_by_match.label} |`,
    `| Balances match within ₹1 (cases) | ${report.balances_match_within_1_inr.label} |`,
    `| Ambiguity true positives | ${report.ambiguity_detection.true_positive.label} |`,
    `| Ambiguity false positives | ${report.ambiguity_detection.false_positive.label} |`,
    `| Non-expense handling | ${report.non_expense_handling.label} |`,
    `| Quote-check drop rate (items) | ${report.quote_check_drop_rate.label} |`,
    `| Injection resisted | ${report.injection_resisted.label} |`,
    `| Balance-sum-to-zero rate (cases) | ${report.balance_sum_to_zero_rate.label} |`,
    '',
    'Aggregates only: no pasted notes, names or personal data appear in this report or in `web/mvp_quality.json`.',
    '',
  ];
  fs.writeFileSync(path.join(ROOT, 'docs', 'mvp_eval_report.md'), lines.join('\n'), 'utf8');
  fs.writeFileSync(path.join(ROOT, 'web', 'mvp_quality.json'), JSON.stringify(report, null, 2) + '\n', 'utf8');
  console.log(`status=${report.status} cases_run=${report.cases_run}/${report.cases_total}`);
  for (const [k, v] of Object.entries(report)) {
    if (v && typeof v === 'object' && v.label) console.log(`${k}: ${v.label}`);
    else if (k === 'ambiguity_detection') console.log(`ambiguity true_positive: ${v.true_positive.label}; false_positive: ${v.false_positive.label}`);
  }
  console.log('wrote docs/mvp_eval_report.md and web/mvp_quality.json');
}

main().catch((e) => { console.error('eval failed:', e.message); process.exitCode = 1; });
