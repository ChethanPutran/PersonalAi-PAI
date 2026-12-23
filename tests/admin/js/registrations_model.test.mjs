// The Registrations page's pure helpers (PAI-SEC-016): modes, invite states, the one-time code message, the form.
import test from 'node:test';
import assert from 'node:assert/strict';
import { daysLeft, inviteChip, inviteCodeMessage, inviteFor, inviteRequest, modeInfo, MODES } from '../../../src/pai/api/admin/static/js/registrations_model.js';

test('every mode the server sends is described with the settings that give it', () => {
  for (const mode of ['open', 'approval', 'invite_only']) {
    assert.ok(MODES[mode].label && MODES[mode].text && MODES[mode].how);
  }
  assert.match(modeInfo('invite_only').how, /allow_registration: false/);
  assert.equal(modeInfo('something_new').label, 'something_new');
});

test('invite states map to chips and an invite without an address is for anyone', () => {
  assert.deepEqual(inviteChip('active'), ['enabled', 'Active']);
  assert.deepEqual(inviteChip('used'), ['completed', 'Used']);
  assert.deepEqual(inviteChip('expired'), ['disabled', 'Expired']);
  assert.equal(inviteFor({ email: null }), 'Anyone');
  assert.equal(inviteFor({ email: 'a@b.c' }), 'a@b.c');
});

test('the code message says who, how long, once, and that it is not shown again', () => {
  const now = Date.parse('2026-12-23T10:00:00Z');
  assert.equal(daysLeft('2026-12-30T10:00:00Z', now), 7);
  assert.equal(daysLeft('2026-12-23T10:00:01Z', now), 1);
  assert.equal(daysLeft('2026-12-01T00:00:00Z', now), 0);
  assert.equal(daysLeft('nope', now), null);
  const m = inviteCodeMessage({ email: 'sam@example.com', expires_at: '2026-12-30T10:00:00Z' }, now);
  assert.match(m, /sam@example\.com can use this code once, for 7 days/); assert.match(m, /not shown again/);
  assert.match(inviteCodeMessage({ email: null, expires_at: '2026-12-24T10:00:00Z' }, now), /^Whoever you give it to can .* for 1 day,/);
  assert.match(inviteCodeMessage({}, now), /for a limited time/);
});

test('the invite form leaves blank fields out and refuses bad values', () => {
  assert.deepEqual(inviteRequest({}), { body: {} });
  assert.deepEqual(inviteRequest({ email: ' a@b.co ', note: ' Sam ', days: '3' }), { body: { email: 'a@b.co', note: 'Sam', days: 3 } });
  assert.match(inviteRequest({ email: 'not-an-email' }).error, /valid email/);
  assert.match(inviteRequest({ note: 'x'.repeat(81) }).error, /80 characters/);
  for (const days of ['0', '91', '2.5', 'abc']) assert.match(inviteRequest({ days }).error, /1 to 90/);
});
