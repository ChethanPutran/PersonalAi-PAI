import test from 'node:test';
import assert from 'node:assert/strict';
import { kpis, recentRows, deviceName, penaltyText, penaltyChips, sameKind, outcomeKind } from '../../../src/pai/api/admin/static/js/shadow_routing.js';

const summary = {
  decisions: 40, scored: 10, free_choice_pct: 25, agreement_pct: 70, agree: 7, disagree: 3, some_no_data: 4, all_no_data: 1,
  stressed_choice: 2, penalties_on_router_pick: { cpu_high: 5, memory_low: 2 }, outcomes: { recorded: 8, failed: 1 },
  recent: [
    { at: 1700000000, capability: 'files.read', router_pick: 'aaaaaaaa-1', shadow_pick: 'bbbbbbbb-2', agrees: false, stressed_choice: true,
      candidates: [{ device_id: 'aaaaaaaa-1', reasons: [{ tag: 'cpu_high', points: -20 }, { tag: 'memory_free', points: 5 }] }, { device_id: 'bbbbbbbb-2', reasons: [] }],
      outcome: { ok: false, error: 'timeout', run_ms: 5 } },
    { at: 1700000100, capability: 'web.search', router_pick: 'bbbbbbbb-2', shadow_pick: 'bbbbbbbb-2', agrees: true, stressed_choice: false, candidates: [], outcome: null },
  ],
};
const devices = [{ id: 'aaaaaaaa-1', name: 'Laptop' }];

test('kpis show the headline numbers and tolerate an empty summary', () => {
  const k = Object.fromEntries(kpis(summary).map((x) => [x.label, x.value]));
  assert.equal(k['Free choice'], '25%');
  assert.equal(k['Scorer agrees'], '70%');
  assert.equal(k['Missing data'], '4 of 10');
  assert.equal(k['Failed tasks'], '1 of 8');
  const empty = Object.fromEntries(kpis({}).map((x) => [x.label, x.value]));
  assert.equal(empty['Free choice'], '—');
  assert.equal(empty['Missing data'], '—');
  assert.ok(kpis({}).every((x) => x.hint));
});

test('device names fall back to a short id', () => {
  assert.equal(deviceName('aaaaaaaa-1', devices), 'Laptop');
  assert.equal(deviceName('bbbbbbbb-2', devices), 'bbbbbbbb');
});

test('recent rows carry names, outcome and the penalties of the router pick', () => {
  const rows = recentRows(summary, devices);
  assert.equal(rows.length, 2);
  assert.deepEqual([rows[0].router, rows[0].scorer, rows[0].agrees, rows[0].stressed], ['Laptop', 'bbbbbbbb', false, true]);
  assert.equal(rows[0].outcome, 'failed: timeout');
  assert.deepEqual(rows[0].penalties, ['cpu_high']);
  assert.equal(rows[1].outcome, '—');
  assert.equal(recentRows(summary, devices, 1).length, 1);
});

test('penaltyText sorts by count', () => {
  assert.equal(penaltyText(summary), 'cpu high ×5, memory low ×2');
  assert.equal(penaltyText({}), 'none');
});

test('kpi tones flag what needs a look and stay neutral without data', () => {
  const t = (sum) => Object.fromEntries(kpis(sum).map((x) => [x.label, x.tone]));
  assert.deepEqual([t(summary)['Scorer agrees'], t(summary)['Stressed choices'], t(summary)['Missing data'], t(summary)['Failed tasks']], ['', 'warn', 'warn', 'warn']);
  assert.equal(t({ agreement_pct: 90 })['Scorer agrees'], 'ok');
  assert.equal(t({ agreement_pct: 40 })['Scorer agrees'], 'warn');
  assert.ok(Object.values(t({})).every((x) => x === ''));
});

test('penalty chips are sorted by count, and the same/outcome chips pick a kind', () => {
  assert.deepEqual(penaltyChips(summary), [{ label: 'cpu high', count: 5 }, { label: 'memory low', count: 2 }]);
  assert.deepEqual(penaltyChips({}), []);
  assert.deepEqual([sameKind({ agrees: true }), sameKind({ agrees: false, stressed: true }), sameKind({ agrees: false })], ['completed', 'paused', 'pending']);
  assert.deepEqual([outcomeKind('ok'), outcomeKind('failed: timeout'), outcomeKind('—')], ['completed', 'failed', 'pending']);
});
