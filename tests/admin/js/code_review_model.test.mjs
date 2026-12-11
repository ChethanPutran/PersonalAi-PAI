// Code Review tab's pure helpers (PAI-OBS-008).
import test from 'node:test';
import assert from 'node:assert/strict';
import { percent, etaText, stateChip, actionsFor, summaryLine, buildStartBody, groupFindings, findingText, isActive }
  from '../../../src/pai/api/admin/static/js/code_review_model.js';

test('percent counts reviewed and failed chunks and never leaves 0..100', () => {
  assert.equal(percent({ chunks_total: 0 }), 0);
  assert.equal(percent({ chunks_total: 4, chunks_done: 1, chunks_failed: 1 }), 50);
  assert.equal(percent({ chunks_total: 2, chunks_done: 9 }), 100);
  assert.equal(percent(undefined), 0);
});

test('etaText', () => {
  assert.equal(etaText(null), ''); assert.equal(etaText(-3), ''); assert.equal(etaText(40), '40s');
  assert.equal(etaText(420), '7m'); assert.equal(etaText(7500), '2h 05m');
});

test('state chips and the actions a person gets', () => {
  assert.deepEqual(stateChip('done'), { cls: 'completed', label: 'done' });
  assert.equal(stateChip('weird').label, 'weird');
  const live = { running: true, progress: { state: 'running', chunks_total: 5 } };
  assert.deepEqual(actionsFor(live), { stop: true, resume: false, remove: false, report: true });
  const stopped = { running: false, progress: { state: 'stopped', chunks_total: 5 } };
  assert.deepEqual(actionsFor(stopped), { stop: false, resume: true, remove: true, report: true });
  const crashed = { running: false, progress: { state: 'running', chunks_total: 5 } };   // saved as running, the server restarted
  assert.equal(actionsFor(crashed).resume, true);
  assert.equal(actionsFor({ running: false, progress: { state: 'done', chunks_total: 5 } }).resume, false);
  assert.equal(isActive({ state: 'stopping' }), true);
});

test('summaryLine only mentions what exists', () => {
  assert.equal(summaryLine({ chunks_done: 3, chunks_total: 9, files_total: 4, findings: 2 }), '3/9 chunks · 4 files · 2 findings');
  assert.match(summaryLine({ chunks_done: 1, chunks_total: 1, files_total: 1, findings: 1, verify_total: 4, verified: 2, chunks_failed: 1, dropped_unquoted: 3 }),
    /2\/4 checked · 1 failed · 3 dropped/);
});

test('buildStartBody leaves empty fields out and parses numbers', () => {
  assert.deepEqual(buildStartBody({ root: ' ', paths: 'src, tests', verify: 'direct', workers: '4', max_hours: '1.5', max_files: 'x', rules: '' }),
    { paths: 'src, tests', verify: 'direct', workers: 4, max_hours: 1.5 });
  assert.deepEqual(buildStartBody({}), {});
});

test('groupFindings groups by folder, most severe first', () => {
  const g = groupFindings([
    { path: 'src/pai/a/x.py', line: 9, severity: 'low' }, { path: 'src/pai/a/x.py', line: 3, severity: 'high' },
    { path: 'src/pai/a/b/c/y.py', line: 1, severity: 'medium' }, { path: 'top.py', line: 1, severity: 'low' }]);
  assert.deepEqual(g.map((x) => x.area), ['.', 'src/pai/a']);                   // deeper paths group under their first three folders
  assert.deepEqual(g[1].items.map((i) => [i.severity, i.line]), [['high', 3], ['medium', 1], ['low', 9]]);
});

test('findingText is plain text for pasting', () => {
  const t = findingText({ severity: 'high', category: 'bug', path: 'a.py', line: 4, claim: 'divides by zero', why: 'b=0', quote: 'a / b',
    suggestion: 'guard', verdict: 'yes', verdict_reason: 'no caller checks', failing_input: 'b=0' });
  assert.match(t, /^\[high\/bug\] a\.py:4 — divides by zero\nWhy: b=0\nCode: a \/ b\nFix: guard\nCheck: yes — no caller checks \(input: b=0\)$/);
  assert.equal(findingText({ severity: 'low', category: 'bug', path: 'a', line: 1, claim: 'c', verdict: 'pending' }), '[low/bug] a:1 — c');
});
