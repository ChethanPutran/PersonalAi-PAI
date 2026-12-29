// How the tools were chosen, step by step (js/tool_selection_model.js). Run: node --test tests/admin/js/
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { selectionSteps } from '../../../src/pai/api/admin/static/js/tool_selection_model.js';
import { llmTiming, reasoningText } from '../../../src/pai/api/admin/static/js/trace_tree.js';

const ATTRS = { always_offered: ['chat', 'schedule'], steps: [
  { by: 'rag', reason: 'rag', confident: true, offered: 5, ms: 41, kept: ['camera.capture', 'chat.reply', 'files.read'], left_out: ['maps.geocode', 'music.play'] },
  { by: 'llm', reason: 'llm:camera', confident: true, offered: 3, ms: 170, kept: ['camera.capture', 'chat.reply'], left_out: ['files.read'] },
] };

test('each step shows what it kept and left out, and what is there for every request', () => {
  const [rag, llm] = selectionSteps(ATTRS);
  assert.deepEqual([rag.label, rag.keptCount, rag.offered, rag.leftOutCount], ['Search by meaning (RAG)', 3, 5, 2]);
  assert.deepEqual(rag.leftOut.map((g) => g.family), ['maps', 'music']);
  assert.deepEqual([llm.label, llm.always, llm.leftOut], ['Model', ['chat'], [{ family: 'files', ids: ['files.read'] }]]);
});

test('a step that could not tell says why and filtered nothing', () => {
  const [s] = selectionSteps({ steps: [{ by: 'llm', reason: 'llm_failed', confident: false, offered: 90, ms: 4000 }] });
  assert.deepEqual([s.filtered, s.why, s.keptCount], [false, 'the model gave no answer in time', 0]);
});

test('older or broken traces have no steps', () => {
  assert.deepEqual([selectionSteps(undefined), selectionSteps({}), selectionSteps({ steps: 'x' }), selectionSteps({ steps: [null, {}] })], [[], [], [], []]);
});

test('reasoning: time and tokens, an estimate is marked, older traces have the time only', () => {
  const ms = (v) => `${v}ms`;
  const text = (res) => reasoningText(llmTiming(res), ms);
  assert.equal(text({ reasoning_ms: 6070, reasoning_tokens: 150, reasoning_tokens_estimated: true }), 'reasoning 6070ms, about 150 tokens');
  assert.equal(text({ ttft_ms: 500, reasoning_tokens: 64 }), 'reasoning 64 tokens');
  assert.equal(text({ ttft_ms: 500, first_text_ms: 900 }), 'reasoning 400ms');
  assert.equal(text({ ttft_ms: 500, reasoning_tokens: 0 }), '');
});

test('the span detail calls no helper that does not exist (a tool row used to stop at "json is not defined", ISS-0476)', () => {
  const source = readFileSync(new URL('../../../src/pai/api/admin/static/js/views/traces.js', import.meta.url), 'utf8');
  assert.doesNotMatch(source, /[^.\w]json\(/);
});
