// The quiet-look helpers of the admin Devices, Users, Usage, Wake words and Artifacts pages (PAI-FE-011 phase 8, A2).
import test from 'node:test';
import assert from 'node:assert/strict';
import {
  deviceTile, switchChips, barTone, resourceBars, pluginCount, usageBar, serverLine, serverSize, parseLimit, avatarTone, userInitials,
  fileTone, expiresSoon,
} from '../../../src/pai/api/admin/static/js/admin_quiet_model.js';

const cost = (v) => `$${v.toFixed(2)}`;

test('a device tile follows its type, unknown types are grey', () => {
  assert.equal(deviceTile('phone').tone, 'green');
  assert.equal(deviceTile('server').tone, 'gray');
  assert.equal(deviceTile('desktop').tone, 'blue');
  assert.equal(deviceTile(undefined).tone, 'gray');
});

test('owner switches come in a fixed order and a missing one is off', () => {
  const chips = switchChips({ remote_install: true, terminal: true });
  assert.deepEqual(chips.map((c) => c.label), ['Remote install: on', 'Remote invoke: off', 'Log streaming: off', 'Resource sharing: off', 'Terminal: on']);
  assert.equal(switchChips(null).every((c) => !c.on), true);
});

test('bars turn orange at 75 % and red at 90 %', () => {
  assert.equal(barTone(10), 'ok');
  assert.equal(barTone(78), 'warn');
  assert.equal(barTone(95), 'danger');
  assert.equal(barTone(null), 'none');
});

test('resource bars keep only the figures a device reported', () => {
  const rows = resourceBars({ cpu: { percent: 23, load1: 1.42, cores: 16 }, memory: { total: 0 }, disk: { total: 1e12, used_pct: 78, free: 2.1e11 } });
  assert.deepEqual(rows.map((r) => r.label), ['CPU', 'Disk']);
  assert.match(rows[0].text, /23% · load 1.4 · 16 cores/);
  assert.equal(rows[1].tone, 'warn');
  assert.deepEqual(resourceBars(null), []);
});

test('GPUs and a battery get meters too; a battery is a warning when it is low', () => {
  const rows = resourceBars({ gpus: [{ name: 'RTX', util: 30, mem_total: 1024, mem_used: 512 }, { name: 'B', util: null }], battery: { percent: 15, charging: false } });
  assert.deepEqual(rows.map((r) => [r.label, r.text, r.tone]), [['GPU 1', '30% · 512 B of 1.0 KB · RTX', 'ok'], ['Battery', '15%', 'warn']]);
  assert.equal(resourceBars({ battery: { percent: 8, charging: true } })[0].tone, 'ok');
  assert.equal(resourceBars({ battery: { percent: 95, charging: false } })[0].tone, 'ok');
});

test('a user row shows plugins as enabled / total', () => {
  assert.equal(pluginCount({ plugins_enabled: 5, plugins_total: 8 }), '5 / 8');
  assert.equal(pluginCount({}), '0 / 0');
});

test('AI use: no limit, the default limit and an exceeded account', () => {
  assert.deepEqual(usageBar({ used_usd: 18.42, unlimited: true, limit_usd: null }, cost), { used: '$18.42', of: 'no limit', pct: 0, tone: 'none' });
  const d = usageBar({ used_usd: 9.21, limit_usd: 10, limit_source: 'default', percent: 92.1, exceeded: false }, cost);
  assert.equal(d.of, 'of $10.00 (default)');
  assert.equal(d.tone, 'warn');
  assert.equal(usageBar({ used_usd: 10, limit_usd: 10, limit_source: 'account', percent: 100, exceeded: true }, cost).tone, 'danger');
  assert.equal(usageBar(undefined, cost), null);
});

test('cloud server line: none, running, and stopped at the limit', () => {
  assert.equal(serverLine(null).state, 'none');
  const run = serverLine({ status: 'running', usage: { used_hours: 41.04, limit_hours: 60, exceeded: false } });
  assert.deepEqual([run.state, run.chipKind, run.hours], ['running', 'online', '41 of 60 h']);
  const lim = serverLine({ status: 'stopped', usage: { used_hours: 90, limit_hours: 90, exceeded: true } });
  assert.deepEqual([lim.state, lim.chipKind, lim.pct], ['stopped · limit', 'error', 100]);
  assert.equal(serverLine({ status: 'stopped', usage: { used_hours: 3, limit_hours: null } }).hours, '3 h');
});

test('server size reads the preset and its resources', () => {
  assert.equal(serverSize({ preset: 'small', resources: { cpus: 2, memory_mb: 4096 } }), 'Small (2 CPU, 4 GB)');
  assert.equal(serverSize({ preset: null, resources: null }), 'Custom');
});

test('a typed limit: empty clears, a number sets, anything else is refused', () => {
  assert.equal(parseLimit(''), null);
  assert.equal(parseLimit(' 12.5 '), 12.5);
  assert.equal(parseLimit('0'), 0);
  assert.equal(parseLimit('-1'), undefined);
  assert.equal(parseLimit('ten'), undefined);
});

test('avatars: two letters and a stable colour', () => {
  assert.equal(userInitials({ display_name: 'Sam Rivera' }), 'SR');
  assert.equal(userInitials({ email: 'priya.nair@example.com' }), 'PN');
  assert.equal(userInitials({ email: 'alex@example.com' }), 'AL');
  assert.equal(avatarTone('u1'), avatarTone('u1'));
});

test('held files: a colour per kind and "soon" under five minutes', () => {
  assert.equal(fileTone('text/markdown'), 'blue');
  assert.equal(fileTone('image/jpeg'), 'teal');
  assert.equal(fileTone('image/png'), 'orange');
  assert.equal(fileTone('text/csv'), 'green');
  assert.equal(fileTone('text/plain'), 'violet');
  assert.equal(fileTone('application/octet-stream'), 'gray');
  assert.equal(expiresSoon(160), true);
  assert.equal(expiresSoon(1260), false);
});
