// Plugin Lab's pure helpers (PAI-PLG-014).
import test from 'node:test';
import assert from 'node:assert/strict';
import { riskKind, metaRows, paramRows, capabilityCards, defaultParams, parseParams, runChips, askVerdict, matchesQuery }
  from '../../../src/pai/api/admin/static/js/plugin_lab_model.js';

const schema = { type: 'object', required: ['path', 'mode'], properties: {
  path: { type: 'string', description: 'where', 'x-pai-kind': 'file' },
  mode: { type: 'string', enum: ['r', 'w'] },
  limit: { type: 'integer', default: 50 },
  tags: { type: 'array', items: { type: 'string' } },
  token: { type: 'string', sensitive: true },
} };

test('risk maps to a chip kind', () => {
  assert.equal(riskKind('low'), 'completed');
  assert.equal(riskKind('HIGH'), 'failed');
  assert.equal(riskKind(undefined), 'pending');
});

test('meta rows keep only what the manifest has', () => {
  const rows = metaRows({ id: 'p', name: 'P', version: '1.0.0', runtime: { kind: 'server', nativeModule: 'x' }, deviceTypes: ['server'], permissions: [] });
  assert.deepEqual(rows.map((r) => r.label), ['Id', 'Name', 'Version', 'Runtime', 'Device types']);
  assert.equal(rows.find((r) => r.label === 'Runtime').value, 'server · x');
});

test('parameter rows show type, required, enum, default, sensitive and file kind', () => {
  const r = Object.fromEntries(paramRows(schema).map((p) => [p.name, p]));
  assert.equal(r.path.required, true); assert.equal(r.path.isFile, true);
  assert.deepEqual(r.mode.enum, ['r', 'w']);
  assert.equal(r.limit.default, 50); assert.equal(r.limit.required, false);
  assert.equal(r.tags.type, 'array<string>');
  assert.equal(r.token.sensitive, true);
  assert.deepEqual(paramRows(null), []);
});

test('capability cards carry risk, confirmation and params', () => {
  const [c] = capabilityCards([{ id: 'files.read', description: 'd', risk: 'high', requires_confirmation: true, permissions: ['files.read'], parameters: schema }]);
  assert.equal(c.riskKind, 'failed'); assert.equal(c.confirm, true); assert.equal(c.params.length, 5); assert.equal(c.hasOutput, false);
});

test('default parameters: required by enum/type, plus declared defaults', () => {
  assert.deepEqual(defaultParams(schema), { path: '', mode: 'r', limit: 50 });
  assert.deepEqual(defaultParams(undefined), {});
});

test('raw parameter box: empty is {}, arrays and bad JSON are refused', () => {
  assert.deepEqual(parseParams('  '), { ok: true, value: {} });
  assert.deepEqual(parseParams('{"a":1}'), { ok: true, value: { a: 1 } });
  assert.equal(parseParams('[1]').ok, false);
  assert.equal(parseParams('{oops').ok, false);
  assert.equal(parseParams('null').ok, false);
});

test('run chips show status, time, executor and device; waiting is a pause not a failure', () => {
  const c = runChips({ status: 'completed', duration_ms: 12.4, executor_id: 'device:x', device_id: 'd1' });
  assert.deepEqual(c.map((x) => x.label), ['completed', '12 ms', 'executor: device:x', 'device: d1']);
  assert.equal(runChips({ status: 'waiting', duration_ms: 1 })[0].kind, 'paused');
  assert.equal(runChips({ status: 'failed', duration_ms: 1 })[0].kind, 'failed');
  assert.deepEqual(runChips(null), []);
});

test('LLM verdict: used, expected match and outside-plugin lines', () => {
  const v = askVerdict({ capabilities_used: ['a', 'b'], matched_expected: false, outside_plugin: ['b'] });
  assert.deepEqual(v.map((x) => x.kind), ['completed', 'failed', 'paused']);
  assert.equal(askVerdict({ capabilities_used: [] })[0].kind, 'paused');
  assert.deepEqual(askVerdict(null), []);
});

test('manifest search matches id, description and parameter names', () => {
  const [c] = capabilityCards([{ id: 'files.read', description: 'Read a file', parameters: schema }]);
  assert.ok(matchesQuery(c, 'READ')); assert.ok(matchesQuery(c, 'limit')); assert.ok(matchesQuery(c, ''));
  assert.ok(!matchesQuery(c, 'zzz'));
});

test('post-install commands given as argument lists read as command lines', () => {
  const r = metaRows({ id: 'p', postInstall: [['python', '-m', 'playwright', 'install', 'chromium']] });
  assert.equal(r.find((x) => x.label === 'Post-install').value, 'python -m playwright install chromium');
});
