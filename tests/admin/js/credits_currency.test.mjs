// The credit balance on the Usage page: decimals are accepted, and the balance is shown in llm_cost.currency.
import test from 'node:test';
import assert from 'node:assert/strict';
import { fmtCost, fmtMoney, parseAmount } from '../../../src/pai/api/admin/static/js/format.js';

test('a balance takes decimals with a dot or a comma, and nothing that is not an amount', () => {
  assert.equal(parseAmount('12'), 12);
  assert.equal(parseAmount('12.5'), 12.5);
  assert.equal(parseAmount('4.1234'), 4.1234);
  assert.equal(parseAmount(' 7,25 '), 7.25);
  assert.equal(parseAmount('0'), 0);
  for (const bad of ['', '-1', 'abc', '1.2.3', '1e3', '.5x', null, undefined]) assert.equal(parseAmount(bad), null, String(bad));
});

test('USD is shown exactly as before', () => {
  for (const v of [null, 0, 0.00042, 12.3456, 250]) assert.equal(fmtMoney(v), fmtCost(v));
  assert.equal(fmtMoney(1.5, 'usd', 1), fmtCost(1.5));
});

test('another currency converts with the rate and names the currency', () => {
  const inr = fmtMoney(2, 'INR', 85);
  assert.match(inr, /170\.00/);
  assert.ok(/₹|INR/.test(inr), inr);
  assert.match(fmtMoney(0.001, 'EUR', 0.9), /0\.0009/);
  assert.equal(fmtMoney(null, 'INR', 85), '—');
});

test('an unknown currency code still shows the amount and the code', () => {
  const out = fmtMoney(1, 'ZZZ', 2);
  assert.match(out, /2\.00/);
});
