// What the admin sees after issuing a one-time password reset code (PAI-SEC-013).
import test from 'node:test';
import assert from 'node:assert/strict';
import { minutesLeft, resetCodeMessage } from '../../../src/pai/api/admin/static/js/password_reset_model.js';

test('minutes left round up, never go negative and refuse a bad date', () => {
  const now = Date.parse('2026-12-16T10:00:00Z');
  assert.equal(minutesLeft('2026-12-16T10:30:00+00:00', now), 30);
  assert.equal(minutesLeft('2026-12-16T10:00:30Z', now), 1);
  assert.equal(minutesLeft('2026-12-16T09:00:00Z', now), 0);
  assert.equal(minutesLeft('not a date', now), null);
  assert.equal(minutesLeft(undefined, now), null);
});

test('the message names the account, the lifetime and the one-time rule', () => {
  const now = Date.parse('2026-12-16T10:00:00Z');
  const m = resetCodeMessage('bob@example.com', '2026-12-16T10:30:00Z', now);
  assert.match(m, /bob@example\.com/); assert.match(m, /for 30 minutes/); assert.match(m, /works once/); assert.match(m, /not shown again/);
  assert.match(resetCodeMessage('', '2026-12-16T10:01:00Z', now), /the user.*for 1 minute,/);
  assert.match(resetCodeMessage('x@y.z', 'bad', now), /for a short time/);
});
