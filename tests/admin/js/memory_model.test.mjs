// Memory inspector's pure helpers (PAI-MEM-010).
import test from 'node:test';
import assert from 'node:assert/strict';
import { when, countsLine, layerSummary, filterItems, trustKind, recallRows, filteredLine, layerLabel }
  from '../../../src/pai/api/admin/static/js/memory_model.js';

test('when: relative for recent, date for old, empty for none', () => {
  const now = Date.parse('2026-12-14T12:00:00Z');
  assert.equal(when(now / 1000 - 30, now), '30 s ago');
  assert.equal(when(now / 1000 - 300, now), '5 min ago');
  assert.equal(when('2026-12-14T09:00:00Z', now), '3 h ago');
  assert.equal(when('2026-12-01T09:30:00Z', now), '2026-12-01 09:30');
  assert.equal(when(null, now), '');
  assert.equal(when('garbage', now), 'garbage');
});

test('countsLine leaves out empty layers', () => {
  assert.equal(countsLine({ episodic: 3, semantic: 0, procedural: 1 }), '3 episodic · 1 procedural');
  assert.equal(countsLine({}), 'nothing');
  assert.equal(countsLine(undefined), 'nothing');
});

test('layerSummary: rows, unknown total, unavailable with the reason', () => {
  assert.equal(layerSummary({ available: true, total: 1 }), '1 row');
  assert.equal(layerSummary({ available: true, total: 4 }), '4 rows');
  assert.equal(layerSummary({ available: true, total: null }), 'available');
  assert.equal(layerSummary({ available: false, note: 'Neo4j down' }), 'Neo4j down');
});

test('filterItems needs every word, looks at key, text and metadata', () => {
  const items = [{ key: 'name', text: 'Alice', metadata: {} }, { text: 'took a photo', metadata: { source: 'tool' } }];
  assert.equal(filterItems(items, '').length, 2);
  assert.deepEqual(filterItems(items, 'ALICE').map((i) => i.key), ['name']);
  assert.equal(filterItems(items, 'photo tool').length, 1);
  assert.equal(filterItems(items, 'photo alice').length, 0);
});

test('trustKind', () => {
  assert.equal(trustKind('trusted'), 'completed');
  assert.equal(trustKind('quarantined'), 'failed');
  assert.equal(trustKind('untrusted'), 'pending');
});

test('recallRows keeps the order the prompt reads: preferences, then past, then the procedure', () => {
  const rows = recallRows({
    long_term: [{ key: 'name', value: 'Alice', trust: 'trusted', importance: 0.9 }],
    semantic: [{ text: 'sem', trust: 'untrusted' }], episodic: [{ text: 'epi', trust: 'untrusted', failed: true }], short_term: [],
    procedural: { goal_pattern: 'take photo', steps: ['camera.capture', 'chat.reply'], success_rate: 0.5, pitfalls: [] },
  });
  assert.deepEqual(rows.map((r) => r.layer), ['long_term', 'semantic', 'episodic', 'procedural']);
  assert.equal(rows[0].text, 'name: Alice');
  assert.equal(rows[2].failed, true);
  assert.match(rows[3].text, /camera\.capture → chat\.reply \(success 50%\)/);
  assert.deepEqual(recallRows(null), []);
});

test('filteredLine', () => {
  assert.equal(filteredLine({ failed: 2, stale: 0, duplicate: 1 }), 'left out of the prompt: 2 failed, 1 duplicate');
  assert.equal(filteredLine({ failed: 0, stale: 0, duplicate: 0 }), '');
  assert.equal(filteredLine(null), '');
});

test('layerLabel falls back to the id', () => {
  assert.equal(layerLabel('knowledge_graph'), 'Knowledge graph');
  assert.equal(layerLabel('zzz'), 'zzz');
});
