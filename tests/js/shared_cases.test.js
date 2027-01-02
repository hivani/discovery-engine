'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { maskText, quoteInText } = require('../../web/lib/text_utils');

const cases = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'shared_cases.json'), 'utf8'));

test('shared masking cases match Python', () => {
  for (const c of cases.masking) {
    assert.equal(maskText(c.input).text, c.expected, `${c.id}: ${c.label}`);
  }
});

test('shared quote check cases match Python', () => {
  for (const c of cases.quotes) {
    assert.equal(quoteInText(c.quote, c.text), c.expected, `${c.id}: ${c.label}`);
  }
});
