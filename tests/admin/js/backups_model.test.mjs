// backups_model.js: the pure helpers behind the admin Backups page (PAI-API-008, board AdminBackups).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { includesText, statusPill, scheduleText, scheduleOptions, scheduleChange, keepOptions, lastFinished, fmtBytes } from '../../../src/pai/api/admin/static/js/backups_model.js';

test('includes reads like the board', () => {
  assert.equal(includesText(['database', 'settings', 'files']), 'Settings, users, notes and documents');
  assert.equal(includesText(['database']), 'Users');
  assert.equal(includesText([]), '—');
  assert.equal(includesText(['files', 'memory', 'database', 'settings']), 'Settings, users, memory, notes and documents');
});

test('status pills and schedule words', () => {
  assert.deepEqual(statusPill('succeeded'), { text: 'Succeeded', cls: 'ok' });
  assert.deepEqual(statusPill('failed'), { text: 'Failed', cls: 'failed' });
  assert.equal(statusPill('running').text, 'Running');
  assert.equal(scheduleText({ enabled: false }), 'Off');
  assert.equal(scheduleText({ enabled: true, schedule: 'daily', at: '03:00' }), 'Every day at 03:00 UTC');
  assert.equal(scheduleText({ enabled: true, schedule: 'weekly', at: '04:30', weekday: 6 }), 'Every Sunday at 04:30 UTC');
});

test('schedule select maps to the PUT body', () => {
  assert.deepEqual(scheduleOptions({ at: '03:00', weekday: 0 }).map((o) => o.value), ['off', 'daily', 'weekly']);
  assert.deepEqual(scheduleChange('off'), { enabled: false });
  assert.deepEqual(scheduleChange('daily'), { enabled: true, schedule: 'daily' });
  assert.deepEqual(scheduleChange('weekly'), { enabled: true, schedule: 'weekly' });
});

test('keep options keep a custom value', () => {
  assert.deepEqual(keepOptions(7).map((o) => o.value), [7, 14, 30, 90]);
  assert.deepEqual(keepOptions(10).map((o) => o.value), [7, 10, 14, 30, 90]);
  assert.equal(keepOptions(30)[2].label, 'The last 30 backups');
});

test('last finished skips a running backup; sizes', () => {
  assert.equal(lastFinished([{ id: 'b', status: 'running' }, { id: 'a', status: 'failed' }]).id, 'a');
  assert.equal(lastFinished([]), null);
  assert.equal(fmtBytes(512), '512 B');
  assert.equal(fmtBytes(1536), '1.5 KB');
  assert.equal(fmtBytes(12 * 1024 * 1024), '12 MB');
  assert.equal(fmtBytes(null), '—');
});
