// The LLM test window's pure helpers: what to show from one run, and when to warn.
import test from 'node:test';
import assert from 'node:assert/strict';
import { reasoningOf, historyLabel, summaryChips, hintFor, pretty, roleLabel } from '../../../src/pai/api/admin/static/js/llm_test_model.js';

const ok = (content, extra = {}, wireMsg = { content }) => ({
  ok: true, role: 'planner', provider: 'local', model: 'Qwen/X', elapsed_ms: 812.4,
  response: { content, finish_reason: 'stop', usage: { prompt_tokens: 12, completion_tokens: 5 }, ...extra },
  wire: { request: { body: {} }, response: { status: 200, body: { choices: [{ message: wireMsg }] } } },
});

test('reasoning comes from reasoning_content or reasoning, else empty', () => {
  assert.equal(reasoningOf(ok('hi', {}, { content: 'hi', reasoning_content: 'because' })), 'because');
  assert.equal(reasoningOf(ok('hi', {}, { content: 'hi', reasoning: 'why' })), 'why');
  assert.equal(reasoningOf(ok('hi')), '');
  assert.equal(reasoningOf({}), '');
  assert.equal(reasoningOf(null), '');
});

test('chips show status, provider and model, time, tokens and finish reason', () => {
  const c = summaryChips(ok('hi'));
  assert.deepEqual(c.map((x) => x.label), ['ok', 'local · Qwen/X', '812 ms', '12 in / 5 out', 'finish: stop']);
  assert.equal(summaryChips({ ok: false, error: 'x', provider: 'local', model: 'm', elapsed_ms: 3 })[0].kind, 'failed');
  assert.equal(summaryChips(ok('hi', { finish_reason: 'length' })).at(-1).kind, 'paused');
  assert.deepEqual(summaryChips(null), []);
});

test('the hint explains an empty reply that was all thinking, a cut-off reply, and stays quiet otherwise', () => {
  assert.match(hintFor(ok('', { finish_reason: 'length' }, { content: null, reasoning_content: 'thinking...' })), /thinking/);
  assert.match(hintFor(ok('', { finish_reason: 'length' })), /cut off by max tokens/);
  assert.match(hintFor(ok('')), /empty reply/);
  assert.match(hintFor(ok('{"a":', { finish_reason: 'length' })), /invalid JSON/);
  assert.equal(hintFor(ok('fine')), '');
  assert.equal(hintFor({ ok: false, error: 'x' }), '');
});

test('history label is one short line', () => {
  const l = historyLabel(ok('a '.repeat(80)));
  assert.match(l, /^planner · Qwen\/X · 812 ms · /);
  assert.ok(l.endsWith('…') && l.length < 120);
  assert.match(historyLabel({ role: 'chat', model: 'm', elapsed_ms: 5, error: 'boom' }), /boom/);
});

test('pretty never throws and role labels name provider and model', () => {
  const loop = {}; loop.self = loop;
  assert.equal(typeof pretty(loop), 'string');
  assert.equal(pretty({ a: 1 }), '{\n  "a": 1\n}');
  assert.equal(roleLabel({ role: 'planner', provider: 'local', model: 'Qwen/X' }), 'planner → local · Qwen/X');
  assert.equal(roleLabel({ role: 'vision', provider: '', model: '' }), 'vision (not configured)');
});
