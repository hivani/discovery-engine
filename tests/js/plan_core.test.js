'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const core = require('../../web/lib/plan_core');

function parsedTrip() {
  return {
    is_expense: true,
    people: ['Asha', 'Me', 'Ravi', 'Neel'],
    items: [
      {
        description: 'Cab to Goa', amount_inr: 3200, paid_by: 'Me',
        shared_by: ['Asha', 'Me', 'Ravi', 'Neel'], shared_basis: 'stated',
        split_type: 'equal', custom_shares: null,
        quote: 'I paid ₹3,200 for the cab to Goa for all four of us', confidence: 1,
      },
      {
        description: 'Museum tickets', amount_inr: 1200, paid_by: 'Asha',
        shared_by: ['Asha', 'Me', 'Ravi'], shared_basis: 'stated',
        split_type: 'equal', custom_shares: null,
        quote: 'Asha paid 1.2k for museum tickets, Neel did not come', confidence: 1,
      },
    ],
    ambiguities: [],
  };
}

const TRIP_TEXT = 'I paid ₹3,200 for the cab to Goa for all four of us. Asha paid 1.2k for museum tickets, Neel did not come.';

test('normalizeAmountText and amountFoundInQuote handle commas, k, lakh and ₹/Rs', () => {
  assert.equal(core.normalizeAmountText('₹3,200'), '3200');
  assert.equal(core.normalizeAmountText('Rs. 1.2 lakh'), '1.2 lakh');
  assert.ok(core.amountFoundInQuote(3200, 'paid ₹3,200 for cab'));
  assert.ok(core.amountFoundInQuote(3200, 'paid Rs 3200 for cab'));
  assert.ok(core.amountFoundInQuote(5000, 'it was 5k'));
  assert.ok(core.amountFoundInQuote(120000, 'around 1.2 lakh'));
  assert.ok(core.amountFoundInQuote(120000, '₹1,20,000'));
  assert.equal(core.amountFoundInQuote(3200, 'paid 320 for cab'), false);
  assert.equal(core.amountFoundInQuote(3200, 'no number here'), false);
});

test('verifyQuote normalises whitespace, case and quote marks; invented quotes fail', () => {
  assert.equal(core.verifyQuote("'split the bill'", 'He said “split   the   bill”'), true);
  assert.equal(core.verifyQuote('PAID FOR ALL', 'we paid for all'), true);
  assert.equal(core.verifyQuote('the app never sends reminders', 'we paid for all'), false);
});

test('validateParsed checks schema, subset rules and custom share sums', () => {
  const ok = core.validateParsed(parsedTrip());
  assert.equal(ok.ok, true);
  assert.deepEqual(ok.errors, []);

  const badShared = parsedTrip();
  badShared.items[0].shared_by = ['Asha', 'Ghost'];
  assert.equal(core.validateParsed(badShared).ok, false);

  const badPayer = parsedTrip();
  badPayer.items[0].paid_by = 'Ghost';
  assert.equal(core.validateParsed(badPayer).ok, false);

  const badCustom = parsedTrip();
  badCustom.items[0].split_type = 'custom';
  badCustom.items[0].custom_shares = { Asha: 1000, Me: 1000, Ravi: 1000, Neel: 1000 };
  const res = core.validateParsed(badCustom);
  assert.equal(res.ok, true);
  assert.ok(res.warnings.some((w) => w.includes('custom shares do not add up')));

  const tooMany = parsedTrip();
  tooMany.items = Array.from({ length: 21 }, () => tooMany.items[0]);
  assert.equal(core.validateParsed(tooMany).ok, false);
});

test('computeBalances uses integer paise and balances sum to exactly zero', () => {
  const p = parsedTrip();
  const res = core.computeBalances(p.items.map((item, index) => ({ item, index })), p.people);
  assert.equal(res.balances_sum_zero, true);
  assert.equal(res.balances_sum_paise, 0);
  assert.equal(res.total_paise, 440000);
  const byName = Object.fromEntries(res.balances.map((b) => [b.person, b.net_paise]));
  // Cab 3200/4 = 800 each; Museum 1200/3 = 400 each.
  assert.equal(byName.Me, 320000 - 120000);
  assert.equal(byName.Asha, 120000 - 120000);
  assert.equal(byName.Ravi, -120000);
  assert.equal(byName.Neel, -80000);
  assert.deepEqual(core.minimalTransfers(res.balances).map((t) => [t.from, t.to, t.amount_inr]), [
    ['Ravi', 'Me', 1200], ['Neel', 'Me', 800],
  ]);
});

test('equal split remainder paise assigned deterministically and still sums to zero', () => {
  const item = {
    description: 'Tea', amount_inr: 10, paid_by: 'Me',
    shared_by: ['B', 'A', 'Me'], split_type: 'equal', custom_shares: null,
  };
  const res = core.computeBalances([{ item, index: 0 }], ['Me', 'A', 'B']);
  assert.equal(res.balances_sum_zero, true);
  const map = Object.fromEntries(res.balances.map((b) => [b.person, b.net_paise]));
  // Sorted shared_by is ['A', 'B', 'Me']; the extra paise goes to 'A'.
  assert.equal(map.A, -334);
  assert.equal(map.B, -333);
  assert.equal(map.Me, 1000 - 333);
});

test('settleByOptions picks payday in 2..7 day window, else +7 days', () => {
  const inWindow = core.settleByOptions('2027-01-05', 10);
  assert.equal(inWindow.recommended.key, 'payday');
  assert.equal(inWindow.recommended.date, '2027-01-10');
  assert.equal(inWindow.recommended.days_ahead, 5);

  const later = core.settleByOptions('2027-01-05', 20);
  assert.equal(later.recommended.key, 'plus_7');
  const paydayOpt = later.options.find((o) => o.key === 'payday');
  assert.equal(paydayOpt.note, 'later than the 7-day goal');

  const noPayday = core.settleByOptions('2027-01-05', null);
  assert.equal(noPayday.recommended.key, 'plus_7');
  assert.equal(noPayday.options.length, 2);

  const monthEnd = core.nextPayday('2027-01-30', 31);
  assert.equal(monthEnd.date, '2027-01-31');
  assert.equal(core.nextPayday('2027-02-01', 31).date, '2027-02-28');
});

test('buildNote contains required neutral sentences and code-computed figures', () => {
  const p = parsedTrip();
  const built = core.buildPlan({ parsed: p, input: TRIP_TEXT, todayISTDate: '2027-01-05', paydayDay: 10 });
  assert.equal(built.ok, true);
  const note = built.plan.note;
  assert.ok(note.includes('Total: ₹4,400'));
  assert.ok(note.includes('Ravi pays Me ₹1,200'));
  assert.ok(note.includes('Neel pays Me ₹800'));
  assert.ok(note.includes('2027-01-10'));
  assert.ok(note.includes('If this date does not work for you, please reply with one that does so we can agree now.'));
  assert.ok(note.includes('If any line looks wrong, please say so before the settle-by date.'));
});

test('buildPlan excludes items with invented quotes and flags unverified amounts', () => {
  const p = parsedTrip();
  p.items[1].quote = 'the app never reminds anyone';
  p.items[0].amount_inr = 9999; // not found in quote
  const built = core.buildPlan({ parsed: p, input: TRIP_TEXT, todayISTDate: '2027-01-05', paydayDay: null });
  assert.equal(built.checks.quotes_verified, false);
  assert.equal(built.checks.amounts_verified, false);
  assert.equal(built.plan.items.length, 1);
  assert.equal(built.plan.items[0].amount_verified, false);
  assert.equal(built.plan.excluded_items.length, 1);
  assert.equal(built.plan.excluded_items[0].reason, 'quote not found in pasted text');
  assert.equal(built.checks.balances_sum_zero, true);
  assert.ok(built.plan.needs_check.some((a) => a.question.includes('amount')));
});

test('buildPlan propagates model ambiguities and does not trust model arithmetic', () => {
  const p = parsedTrip();
  p.ambiguities = [{ item_index: 0, question: 'Was the cab shared by everyone?' }];
  const built = core.buildPlan({ parsed: p, input: TRIP_TEXT, todayISTDate: '2027-01-05', paydayDay: null });
  assert.ok(built.plan.needs_check.some((a) => a.question === 'Was the cab shared by everyone?'));
  assert.equal(built.plan.total_inr, 4400);
});
