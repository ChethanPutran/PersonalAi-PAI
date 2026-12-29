// Latency of one request (Traces overview): three parts that add up to the wait, and the steps inside each.
import test from 'node:test';
import assert from 'node:assert/strict';
import { buildLatency, covered, PHASE } from '../../../src/pai/api/admin/static/js/trace_latency_model.js';

/** Spans as [id, parent, name, startMs, durationMs, attributes]; `null` duration = still running. */
function trace(spans, { root = 'orchestrator.run', total = 10000 } = {}) {
  const ev = [];
  const push = (id, parent, name, at, ms, attributes = {}, kind = 'span') => {
    ev.push({ span_id: id, parent_span_id: parent, kind: `${kind}.start`, name, timestamp: 100 + at / 1000, attributes });
    if (ms != null) ev.push({ span_id: id, parent_span_id: parent, kind: `${kind}.end`, name, timestamp: 100 + (at + ms) / 1000, duration_ms: ms, attributes });
  };
  push('root', null, root, 0, total, {}, 'trace');
  for (const s of spans) push(...s);
  return ev;
}
const llm = (span, at, ms, response) => [
  { span_id: span, parent_span_id: null, kind: 'llm.request', name: 'llm:local:m', timestamp: 100 + at / 1000, attributes: {} },
  { span_id: span, parent_span_id: null, kind: 'llm.response', name: 'llm:local:m', timestamp: 100 + (at + ms) / 1000, duration_ms: ms, attributes: response },
];

const REQUEST = trace([
  ['dev', 'root', 'orchestrator.device_snapshot', 0, 100],
  ['pl', 'root', 'orchestrator.planner', 100, 5900],
  ['int', 'pl', 'planner.create_plan_internal', 100, 5900],
  ['dec', 'int', 'decomposer.decompose', 100, 4900],
  ['mem', 'dec', 'memory.recall', 100, 300],
  ['sel', 'dec', 'capability_selector.select', 400, 1500],
  ['rag', 'sel', 'capability_selector.rag', 400, 200],
  ['fam', 'sel', 'capability_selector.families', 600, 1300],
  ['famr', 'fam', 'router.generate_request', 600, 1300, { route: 'planner_capability_select' }],
  ['call', 'dec', 'router.generate_request', 2000, 3000, { route: 'planner' }],
  ['ver', 'int', 'planner.verify', 5000, 1000],
  ['ex', 'root', 'orchestrator.execute_plan', 6000, 4000],
  ['a', 'ex', 'dag.task:camera.capture', 6000, 2000],
  ['ok', 'a', 'task.confirm', 6000, 1500],
  ['run', 'a', 'executor.device.execute_task', 7500, 500],
  ['b', 'ex', 'dag.task:files.list', 6000, 1000],
  ['rep', 'ex', 'orchestrator.chat_reply', 8000, 2000],
  ['store', 'root', 'orchestrator.store_interaction', 10000, 700],
]).concat(llm('famr', 600, 1300, { ttft_ms: 1200, prompt_tokens: 500, completion_tokens: 4 }), llm('call', 2000, 3000, { ttft_ms: 500, first_text_ms: 2500 }));

const part = (l, id) => l.phases.find((p) => p.id === id);
const names = (p) => p.steps.map((s) => `${'-'.repeat(s.depth)}${s.label}`);

test('the three parts follow each other and add up to the whole wait', () => {
  const l = buildLatency(REQUEST);
  assert.deepEqual(l.phases.map((p) => [p.id, Math.round(p.durationMs)]), [[PHASE.BEFORE, 2000], [PHASE.PLANNING, 4000], [PHASE.EXECUTION, 4000]]);
  assert.equal(Math.round(l.totalMs), 10000);
  assert.equal(l.running, false);
});

test('before planning: devices, memory, tool selection with its own steps, building the prompt', () => {
  const p = part(buildLatency(REQUEST), PHASE.BEFORE);
  assert.deepEqual(names(p), ['Reading your devices', 'Recalling memory', 'Choosing the tools', '-Search by meaning (RAG)', '-Model picks the tool families', 'Building the prompt']);
  assert.deepEqual(p.steps[4].model, { firstTokenMs: 1200, reasoningMs: null, reasoningTokens: null, reasoningEstimated: null, promptTokens: 500, completionTokens: 4 });
  assert.equal(Math.round(p.otherMs), 0);
});

test('planning: the model call with its thinking time, then the check', () => {
  const p = part(buildLatency(REQUEST), PHASE.PLANNING);
  assert.deepEqual(names(p), ['Model writes the plan', 'Checking the plan']);
  assert.equal(p.steps[0].model.reasoningMs, 2000);
});

test('execution: each tool with the wait for approval marked, tasks side by side counted once', () => {
  const p = part(buildLatency(REQUEST), PHASE.EXECUTION);
  assert.deepEqual(names(p), ['Tool: camera.capture', '-Waiting for your approval', '-Running it', 'Tool: files.list', 'Writing the reply']);
  assert.equal(p.steps[1].wait, true);
  assert.equal(Math.round(p.otherMs), 0);
  assert.equal(covered([[0, 2], [1, 3], [5, 6]]), 4);
});

test('work after the answer is not part of the wait', () => {
  const l = buildLatency(REQUEST);
  assert.deepEqual(l.after.map((a) => [a.label, Math.round(a.durationMs)]), [['Saving to memory', 700]]);
  assert.ok(!l.phases.some((p) => p.steps.some((s) => s.nodeId === 'store')));
});

test('a trace from before the RAG step had a span shows it as the time ahead of the model', () => {
  const l = buildLatency(trace([
    ['pl', 'root', 'orchestrator.planner', 0, 5000], ['dec', 'pl', 'decomposer.decompose', 0, 5000],
    ['sel', 'dec', 'capability_selector.select', 0, 1000, { rag_reason: 'rag' }], ['fam', 'sel', 'capability_selector.families', 300, 700],
    ['call', 'dec', 'router.generate_request', 1000, 4000, { route: 'planner' }],
  ]));
  const rag = part(l, PHASE.BEFORE).steps[1];
  assert.deepEqual([rag.label, Math.round(rag.durationMs)], ['Search by meaning (RAG)', 300]);
});

test('the reply is streamed: its model timing is recorded next to the call, not inside it', () => {
  const l = buildLatency(trace([['pl', 'root', 'orchestrator.planner', 0, 100], ['rep', 'root', 'orchestrator.chat_reply', 1000, 7000], ['call', 'rep', 'router.stream_request', 1050, 7000, { route: 'chat' }]])
    .concat(llm('rep', 1060, 5900, { ttft_ms: 1996.8, prompt_tokens: 4040, completion_tokens: 118 })));
  const reply = part(l, PHASE.EXECUTION).steps.find((s) => s.label === 'Model writes the reply');
  assert.deepEqual([reply.model.firstTokenMs, reply.model.promptTokens, reply.model.completionTokens], [1996.8, 4040, 118]);
});

test('no planner call (small talk): no planning part; a span nobody named shows its own name', () => {
  const l = buildLatency(trace([['pl', 'root', 'orchestrator.planner', 0, 100], ['x', 'root', 'something.new', 100, 900], ['rep', 'root', 'orchestrator.chat_reply', 1000, 9000]]));
  assert.equal(part(l, PHASE.PLANNING).durationMs, 0);
  assert.deepEqual(names(part(l, PHASE.EXECUTION)), ['something.new', 'Writing the reply']);
});

test('a request still being planned has a running part and nothing after it', () => {
  const l = buildLatency(trace([['pl', 'root', 'orchestrator.planner', 0, null], ['dec', 'pl', 'decomposer.decompose', 0, null], ['call', 'dec', 'router.generate_request', 500, null, { route: 'planner' }]], { total: null })
    .concat(llm('call', 500, 1500, {})));
  assert.equal(l.running, true);
  assert.deepEqual(l.phases.map((p) => Math.round(p.durationMs)), [500, 1500, 0]);
});

test('only a chat request has this view', () => {
  assert.equal(buildLatency(trace([], { root: 'orchestrator.execute_action' })), null);
  assert.equal(buildLatency([]), null);
});
