// The admin sign-in's two-step verification step (PAI-SEC-014).
import test from 'node:test';
import assert from 'node:assert/strict';
import { DIGITS, digitsAfterInput, codeOf, normalizeRecovery, twoFactorMessage } from '../../../src/pai/api/admin/static/js/two_factor_model.js';

const empty = () => Array(DIGITS).fill('');

test('typing a digit fills its box and moves on; other characters are dropped', () => {
  let r = digitsAfterInput(empty(), 0, '7');
  assert.deepEqual(r.digits, ['7', '', '', '', '', '']);
  assert.equal(r.focus, 1);
  r = digitsAfterInput(r.digits, 1, 'x');
  assert.deepEqual(r.digits, ['7', '', '', '', '', '']);
  assert.equal(r.focus, 1);
});

test('a pasted code spreads over the boxes and stops at the last one', () => {
  const r = digitsAfterInput(empty(), 0, '123 456');
  assert.deepEqual(r.digits, ['1', '2', '3', '4', '5', '6']);
  assert.equal(r.focus, 5);
  const late = digitsAfterInput(empty(), 4, '98765');
  assert.deepEqual(late.digits, ['', '', '', '', '9', '8']);
});

test('the code is there only when every box holds a digit', () => {
  assert.equal(codeOf(['1', '2', '3', '4', '5', '6']), '123456');
  assert.equal(codeOf(['1', '2', '', '4', '5', '6']), '');
  assert.equal(codeOf(undefined), '');
});

test('clearing a box keeps the focus there', () => {
  const r = digitsAfterInput(['1', '2', '3', '', '', ''], 2, '');
  assert.deepEqual(r.digits, ['1', '2', '', '', '', '']);
  assert.equal(r.focus, 2);
});

test('recovery codes are grouped and upper case', () => {
  assert.equal(normalizeRecovery('abcd efgh'), 'ABCD-EFGH');
  assert.equal(normalizeRecovery('ab'), 'AB');
  assert.equal(normalizeRecovery('abcd-efgh-zz'), 'ABCD-EFGH');
});

test('refusals read as plain words', () => {
  assert.match(twoFactorMessage('invalid_code'), /not right/);
  assert.match(twoFactorMessage('too_many_attempts'), /five minutes/);
  assert.match(twoFactorMessage('challenge_expired'), /again/);
  assert.equal(twoFactorMessage(''), 'Verification failed. Try again.');
});
