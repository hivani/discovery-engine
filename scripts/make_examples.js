'use strict';
// Generates web/settle-plan/examples.json by running plan_core.js on hand-written parsed JSON.
const fs = require('node:fs');
const path = require('node:path');
const { buildPlan } = require('../web/lib/plan_core');

const TODAY = '2027-01-05'; // fixed date so example outputs are deterministic

const EXAMPLES = [
  {
    id: 'trip_friends',
    label: 'Trip with friends (one person skips an activity)',
    text: 'Weekend trip: Me paid ₹3,200 for the cab for all four of us (Asha, Me, Ravi, Neel). Asha paid 1.2k for museum tickets, Neel did not come. Ravi paid Rs 900 for snacks for everyone.',
    payday_day: 10,
    parsed: {
      is_expense: true,
      people: ['Asha', 'Me', 'Ravi', 'Neel'],
      items: [
        {
          description: 'Cab to the trip', amount_inr: 3200, paid_by: 'Me',
          shared_by: ['Asha', 'Me', 'Ravi', 'Neel'], shared_basis: 'stated',
          split_type: 'equal', custom_shares: null,
          quote: 'Me paid ₹3,200 for the cab for all four of us (Asha, Me, Ravi, Neel)', confidence: 1,
        },
        {
          description: 'Museum tickets', amount_inr: 1200, paid_by: 'Asha',
          shared_by: ['Asha', 'Me', 'Ravi'], shared_basis: 'stated',
          split_type: 'equal', custom_shares: null,
          quote: 'Asha paid 1.2k for museum tickets, Neel did not come', confidence: 1,
        },
        {
          description: 'Snacks', amount_inr: 900, paid_by: 'Ravi',
          shared_by: ['Asha', 'Me', 'Ravi', 'Neel'], shared_basis: 'stated',
          split_type: 'equal', custom_shares: null,
          quote: 'Ravi paid Rs 900 for snacks for everyone', confidence: 1,
        },
      ],
      ambiguities: [],
    },
  },
  {
    id: 'flatmates_unequal',
    label: 'Flatmates with unequal shares',
    text: 'House groceries this month: Me paid ₹6,000. Asha uses the big room and agreed to pay ₹2,500, Me ₹2,000, Ravi ₹1,500. Ravi also paid ₹800 for the cleaner for all three of us.',
    payday_day: null,
    parsed: {
      is_expense: true,
      people: ['Me', 'Asha', 'Ravi'],
      items: [
        {
          description: 'Groceries', amount_inr: 6000, paid_by: 'Me',
          shared_by: ['Me', 'Asha', 'Ravi'], shared_basis: 'stated',
          split_type: 'custom', custom_shares: { Me: 2000, Asha: 2500, Ravi: 1500 },
          quote: 'Me paid ₹6,000. Asha uses the big room and agreed to pay ₹2,500, Me ₹2,000, Ravi ₹1,500', confidence: 1,
        },
        {
          description: 'Cleaner', amount_inr: 800, paid_by: 'Ravi',
          shared_by: ['Me', 'Asha', 'Ravi'], shared_basis: 'stated',
          split_type: 'equal', custom_shares: null,
          quote: 'Ravi also paid ₹800 for the cleaner for all three of us', confidence: 1,
        },
      ],
      ambiguities: [],
    },
  },
  {
    id: 'colleague_lunch',
    label: 'Colleague lunch',
    text: 'Team lunch today: I paid ₹1,450 for lunch for Me, Asha and Ravi. Asha paid ₹180 for the auto back for all three of us.',
    payday_day: null,
    parsed: {
      is_expense: true,
      people: ['Me', 'Asha', 'Ravi'],
      items: [
        {
          description: 'Team lunch', amount_inr: 1450, paid_by: 'Me',
          shared_by: ['Me', 'Asha', 'Ravi'], shared_basis: 'stated',
          split_type: 'equal', custom_shares: null,
          quote: 'I paid ₹1,450 for lunch for Me, Asha and Ravi', confidence: 1,
        },
        {
          description: 'Auto back', amount_inr: 180, paid_by: 'Asha',
          shared_by: ['Me', 'Asha', 'Ravi'], shared_basis: 'stated',
          split_type: 'equal', custom_shares: null,
          quote: 'Asha paid ₹180 for the auto back for all three of us', confidence: 1,
        },
      ],
      ambiguities: [],
    },
  },
];

const out = EXAMPLES.map((ex) => {
  const built = buildPlan({
    parsed: ex.parsed,
    input: ex.text,
    todayISTDate: TODAY,
    paydayDay: ex.payday_day,
  });
  if (!built.ok || !built.checks.balances_sum_zero || !built.checks.quotes_verified || !built.checks.amounts_verified) {
    throw new Error(`Example ${ex.id} failed checks: ${JSON.stringify(built.checks || built.errors)}`);
  }
  return {
    id: ex.id,
    label: ex.label,
    example_badge: 'Example (no live AI)',
    text: ex.text,
    payday_day: ex.payday_day,
    parsed: ex.parsed,
    today_ist: TODAY,
    plan: built.plan,
    checks: built.checks,
  };
});

const dest = path.join(__dirname, '..', 'web', 'settle-plan', 'examples.json');
fs.mkdirSync(path.dirname(dest), { recursive: true });
fs.writeFileSync(dest, JSON.stringify(out, null, 2) + '\n', 'utf8');
console.log('wrote', path.basename(dest), out.length, 'examples');
for (const e of out) console.log(' ', e.id, e.plan.total_label, e.plan.transfers.map((t) => `${t.from}→${t.to} ${t.amount_label}`).join(', '));
