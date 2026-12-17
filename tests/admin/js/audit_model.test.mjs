// audit_model.js: the pure helpers behind the admin Audit log screen (PAI-SEC-014).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  SEGMENTS, auditParams, segmentLabel, actorText, targetText, outcomeChip, rangeText, memoryNote, detailRows, exportName,
} from '../../../src/pai/api/admin/static/js/audit_model.js';

test('segments start with the board\'s five, then Access and Runs', () => {
  assert.deepEqual(SEGMENTS.map((s) => s.label), ['All', 'Users', 'Devices', 'Plugins', 'Settings', 'Access', 'Runs']);
  assert.equal(SEGMENTS[0].id, null);
});

test('request parameters leave empty filters out and page by default', () => {
  assert.deepEqual(auditParams({ category: null, outcome: '', q: '  ', routine: false, offset: 0, limit: 50 }), { limit: '50', offset: '0' });
  assert.deepEqual(auditParams({ category: 'users', outcome: 'denied', q: ' limit ', routine: true, offset: 50, limit: 50 }),
    { category: 'users', outcome: 'denied', q: 'limit', routine: 'true', limit: '50', offset: '50' });
  assert.deepEqual(auditParams({ category: 'devices', offset: 100 }, { page: false }), { category: 'devices' });
});

test('segment labels carry the count, All the sum', () => {
  const counts = { users: 3, devices: 0, plugins: 2 };
  assert.equal(segmentLabel(SEGMENTS[0], counts), 'All 5');
  assert.equal(segmentLabel(SEGMENTS[1], counts), 'Users 3');
  assert.equal(segmentLabel(SEGMENTS[2], counts), 'Devices');
  assert.equal(segmentLabel(SEGMENTS[0], undefined), 'All');
});

test('who: e-mail, else a short id, else System', () => {
  assert.equal(actorText({ actor: 'sam@example.com', actor_id: 'u1' }), 'sam@example.com');
  assert.equal(actorText({ actor_id: '0123456789abcdef' }), '01234567…');
  assert.equal(actorText({ actor_id: 'u1' }), 'u1');
  assert.equal(actorText({}), 'System');
  assert.equal(targetText({ target: 'Desk Linux' }), 'Desk Linux');
  assert.equal(targetText({}), '—');
});

test('only denials, and allowed access decisions, get a chip', () => {
  assert.deepEqual(outcomeChip({ outcome: 'denied', category: 'devices' }), { status: 'failed', label: 'denied' });
  assert.deepEqual(outcomeChip({ outcome: 'allowed', category: 'access' }), { status: 'completed', label: 'allowed' });
  assert.equal(outcomeChip({ outcome: 'allowed', category: 'users' }), null);
  assert.equal(outcomeChip({ outcome: 'none' }), null);
});

test('range and memory note', () => {
  assert.equal(rangeText({ matched: 120, offset: 50, rows: new Array(50) }), 'Showing 51–100 of 120');
  assert.equal(rangeText({ matched: 0, offset: 0, rows: [] }), '');
  const note = memoryNote({ kept: 1234, capacity: 10000, oldest_at: 'x' }, () => 'Today 09:00');
  assert.match(note, /1,234 of at most 10,000 events since Today 09:00/);
  assert.match(note, /A restart clears it/);
  assert.match(memoryNote(null, () => ''), /0 of at most 0 events\./);
  const kept = memoryNote({ persisted: true, kept: 52000, retention_days: 90, oldest_at: 'x' }, () => '2 Oct 08:00');
  assert.equal(kept, '52,000 events since 2 Oct 08:00. Each event is kept for 90 days, then deleted.');
  assert.doesNotMatch(kept, /restart/);
  assert.match(memoryNote({ persisted: true, kept: 1, retention_days: 1 }, () => ''), /kept for 1 day, then/);
});

test('detail rows skip empty values and list details in key order', () => {
  const rows = detailRows({ id: 'e1', type: 'admin_action', outcome: 'none', actor: 'sam@example.com', actor_id: 'u1',
    target: 'web_search for priya@example.com', reason: '', details: { plugin: 'web_search', action: 'user_plugin_disable' } });
  assert.deepEqual(rows.map(([k]) => k), ['Type', 'Who', 'Target', 'action', 'plugin', 'Event id']);
  assert.equal(rows[1][1], 'sam@example.com (u1)');
});

test('export file name says the kind and the day', () => {
  assert.equal(exportName({ category: 'users' }, new Date(2026, 11, 7)), 'pai-audit-users-2026-12-07.json');
  assert.equal(exportName({}, new Date(2026, 0, 17)), 'pai-audit-all-2026-01-17.json');
});
