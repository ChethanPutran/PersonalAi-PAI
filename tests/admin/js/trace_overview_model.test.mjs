import test from 'node:test';
import assert from 'node:assert/strict';
import { buildOverview, valueSize, isLongValue, memoryByOp, offeredFamilies, TOOL_STATUS, STATUS_CHIP, LONG_VALUE_CHARS, PROVIDER_STEP } from '../../../src/pai/api/admin/static/js/trace_overview_model.js';

// ---- a tiny trace writer: the same event shapes the tracer stores (span.start/end, llm.*, tool.*) ----
function writer(traceId, t0 = 1000) {
  const events = [];
  let clock = t0;
  const tick = () => (clock += 0.01);
  return {
    events,
    root(name, attrs = {}, { end = true, endAttrs = {}, error = null } = {}) {
      events.unshift({ trace_id: traceId, span_id: 'root', parent_span_id: null, kind: 'trace.start', name, timestamp: t0, attributes: attrs });
      return () => { if (end) events.push({ trace_id: traceId, span_id: 'root', parent_span_id: null, kind: 'trace.end', name, timestamp: tick(), duration_ms: 900, attributes: { status: error ? 'failed' : 'completed', ...endAttrs }, error }); };
    },
    span(id, parent, name, start = {}, { end = {}, error = null, open = false, ms = 5 } = {}) {
      events.push({ trace_id: traceId, span_id: id, parent_span_id: parent, kind: 'span.start', name, timestamp: tick(), attributes: start });
      return () => { if (!open) events.push({ trace_id: traceId, span_id: id, parent_span_id: parent, kind: 'span.end', name, timestamp: tick(), duration_ms: ms, attributes: { ...start, ...end }, error }); };
    },
    llm(spanId, { provider = 'airouter', model = 'm', route, prompt, response, tokens = [100, 10], cost = 0.001, ttft = 120, finish = 'stop', error = null }) {
      const name = `llm:${provider}:${model}`;
      events.push({ trace_id: traceId, span_id: spanId, parent_span_id: null, kind: 'llm.request', name, timestamp: tick(), attributes: { provider, model, route, prompt } });
      events.push({ trace_id: traceId, span_id: spanId, parent_span_id: null, kind: 'llm.response', name, timestamp: tick(), duration_ms: 800, error,
        attributes: { provider, model, route, prompt, response, prompt_tokens: tokens[0], completion_tokens: tokens[1], total_tokens: tokens[0] + tokens[1], cost_usd: cost, cost_source: 'configured', ttft_ms: ttft, avg_token_ms: 12.5, tokens_per_second: 40, finish_reason: finish } });
    },
    tool(spanId, { capability, plugin, device_id, parameters, result, error = null }) {
      const name = `tool:${capability}`;
      events.push({ trace_id: traceId, span_id: spanId, parent_span_id: null, kind: 'tool.call', name, timestamp: tick(), attributes: { capability, plugin, device_id, parameters } });
      events.push({ trace_id: traceId, span_id: spanId, parent_span_id: null, kind: 'tool.result', name, timestamp: tick(), duration_ms: 40, error, attributes: { capability, plugin, device_id, parameters: {}, ...(result !== undefined ? { result } : {}), ...(error ? { error_message: error } : {}) } });
    },
  };
}

const PLAN1 = { id: 'plan_1', goal: 'tidy my logs', tasks: [
  { id: 't1', capability: 'files.list', parameters: { path: '/data/pai/logs' }, depends_on: [] },
  { id: 't2', capability: 'shell.exec', parameters: { command: 'rm -rf /' }, depends_on: ['t1'] },
  { id: 't3', capability: 'notes.create', parameters: { title: 'logs' }, depends_on: ['t1'] },
  { id: 't4', capability: 'web.search', parameters: { query: 'log rotation' }, depends_on: [] },
  { id: 't5', capability: 'plan.continue', parameters: {}, depends_on: ['t1'] },
] };
const PLAN2 = { id: 'plan_2', goal: 'tidy my logs', tasks: [{ id: 's2a', capability: 'files.read', parameters: { path: '' }, depends_on: [] }] };
const PLAN3 = { id: 'plan_3', goal: 'tidy my logs', tasks: [{ id: 's2a_fix', capability: 'files.read', parameters: { path: '/data/pai/logs/a.log' }, depends_on: [] }] };

/** A staged request with a replan: a denied step, one waiting for approval, a timeout, a failure, memory, three plans. */
function bigTrace() {
  const w = writer('req1');
  const endRoot = w.root('orchestrator.run', { user_id: 'u1', goal: 'tidy my logs' });
  w.span('strat', 'root', 'orchestrator.strategy', {}, { end: { strategy: 'staged' } })();
  const endRoute = w.span('route', 'root', 'orchestrator.route');
  const endRg = w.span('rg1', 'route', 'router.generate_request', { route: 'chat' });
  w.llm('rg1', { model: 'haiku', route: 'chat', prompt: 'CHAT or ACT?', response: 'ACT', tokens: [190, 5], cost: 0.00002 });
  endRg(); endRoute();
  w.events.find((e) => e.span_id === 'route' && e.kind === 'span.end').attributes = { route: 'act', how: 'llm' };
  const endPlanner = w.span('planner', 'root', 'orchestrator.planner', { goal: 'tidy my logs' }, { end: { strategy: 'staged', plan_id: 'plan_1', task_count: 5, plan_same_as_span: 'pci1' } });
  const endPci = w.span('pci1', 'planner', 'planner.create_plan_internal', {}, { end: { plan_id: 'plan_1', plan: PLAN1 } });
  const endDec = w.span('dec1', 'pci1', 'decomposer.decompose', { goal: 'tidy my logs' }, { end: { 'prompt.id': 'planning.goal_decomposition', 'prompt.version': 'v1.3.12', retrieval: 'ranked', retrieval_by: 'keywords',
    retrieval_shown_ids: ['files.list', 'files.read', 'shell.exec', 'notes.create', 'web.search'], retrieval_of: 93, retrieval_hidden_families: ['maps', 'docker'], task_count: 5, llm_ms: 2100, response: '[{"id":"t1"}]' } });
  const endRecall = w.span('rec1', 'dec1', 'memory.recall', { user_id: 'u1' }, { end: { counts: { short_term: 2, episodic: 0, semantic: 3, long_term: 1, procedural: 0 } } });
  w.span('st1', 'rec1', 'short_term.get_recent', {}, { end: { returned: 2 } })();
  w.span('lt1', 'rec1', 'long_term.get_relevant', {}, { end: { result_count: 1 } })();
  w.span('ep1', 'rec1', 'episodic.search_text', {}, { end: { result_count: 0 } })();
  w.span('vs1', 'rec1', 'vector_store.search', {}, { end: { result_count: 3 } })();
  w.span('kg1', 'rec1', 'knowledge_graph.query', {}, { end: { skipped: 'unavailable' } })();
  endRecall();
  const endRg2 = w.span('rg2', 'dec1', 'router.generate_request', { route: 'planner' });
  w.llm('rg2', { model: 'sonnet', route: 'planner', prompt: 'P'.repeat(5000), response: '[{"id":"t1"}]', tokens: [3600, 70], cost: 0.0079 });
  endRg2(); endDec();
  w.span('ver1', 'pci1', 'planner.verify', {}, { end: { valid: true } })();
  endPci(); endPlanner();

  const endExec = w.span('exec', 'root', 'orchestrator.execute_plan', { plan_id: 'plan_1' });
  // t1: ran on a device, through the device executor (tool.call/tool.result inside it)
  const endD1 = w.span('d1', 'exec', 'dag.task:files.list', { task_id: 't1', capability: 'files.list', task: PLAN1.tasks[0] });
  const endR1 = w.span('r1', 'd1', 'task_runner.run:files.list', { task_id: 't1', capability: 'files.list', parameters: { path: '/data/pai/logs' } }, { end: { plugin_id: 'files_server', device_id: 'dev-server', executor_id: 'device', status: 'completed' }, ms: 220 });
  w.span('a1', 'r1', 'task_runner.authorize', {}, { end: { effect: 'allow', reason: 'granted' } })();
  const endX1 = w.span('x1', 'r1', 'executor.device.execute_task', { capability: 'files.list', device_id: 'dev-server', plugin_id: 'files_server', parameters: { path: '/data/pai/logs' } },
    { end: { result: { success: true, error: null, executor_id: 'device', device_id: 'dev-server', output: { entries: ['a.log', 'b.log'] }, output_descriptor: { kind: 'json', size: 30 } } } });
  w.tool('x1', { capability: 'files.list', plugin: 'files_server', device_id: 'dev-server', parameters: { path: '/data/pai/logs' }, result: { entries: ['a.log', 'b.log'] } });
  endX1(); endR1(); endD1();
  // t2: denied by policy
  const endD2 = w.span('d2', 'exec', 'dag.task:shell.exec', { task_id: 't2', capability: 'shell.exec' }, { error: 'PermissionError: Authorization denied: blocked command' });
  const endR2 = w.span('r2', 'd2', 'task_runner.run:shell.exec', { task_id: 't2', capability: 'shell.exec', parameters: { command: 'rm -rf /' } }, { error: 'PermissionError: Authorization denied: blocked command' });
  w.span('a2', 'r2', 'task_runner.authorize', {}, { end: { effect: 'deny', reason: 'blocked command' } })();
  endR2(); endD2();
  // t3: needs the user's approval, still waiting (nothing ended)
  const endD3 = w.span('d3', 'exec', 'dag.task:notes.create', { task_id: 't3', capability: 'notes.create' }, { open: true });
  const endR3 = w.span('r3', 'd3', 'task_runner.run:notes.create', { task_id: 't3', capability: 'notes.create', parameters: { title: 'logs' } }, { open: true });
  w.span('c3', 'r3', 'task.confirm', { reason: 'writes a note' }, { open: true });
  endR3(); endD3();
  // t4: the device never answered
  const endD4 = w.span('d4', 'exec', 'dag.task:web.search', { task_id: 't4', capability: 'web.search' });
  const endR4 = w.span('r4', 'd4', 'task_runner.run:web.search', { task_id: 't4', capability: 'web.search', parameters: { query: 'log rotation' } });
  w.span('x4', 'r4', 'executor.device.execute_task', { capability: 'web.search', device_id: 'dev-phone' }, { error: 'timeout', end: { cancel_sent_on_timeout: true,
    result: { success: false, error: 'Device dev-phone did not respond in 30s', output: null } } })();
  endR4(); endD4();
  endExec();

  // stage 2: planned from stage 1's results, its step failed on bad input
  const endStage = w.span('stage2', 'root', 'orchestrator.stage', { stage: 2, max_stages: 2, strategy: 'staged' }, { end: { plan_id: 'plan_2', plan: PLAN2 } });
  const endPci2 = w.span('pci2', 'stage2', 'planner.create_plan_internal', {}, { end: { plan_id: 'plan_2', plan: PLAN2 } });
  w.span('dec2', 'pci2', 'decomposer.decompose', {}, { end: { 'prompt.id': 'planning.goal_decomposition', 'prompt.version': 'v1.3.12', capabilities: ['files.read', 'chat.reply'], capability_count: 2, task_count: 1 } })();
  endPci2();
  const endD5 = w.span('d5', 'stage2', 'dag.task:files.read', { task_id: 's2a', capability: 'files.read' });
  const endR5 = w.span('r5', 'd5', 'task_runner.run:files.read', { task_id: 's2a', capability: 'files.read', parameters: { path: '' } });
  w.span('x5', 'r5', 'executor.device.execute_task', { capability: 'files.read' }, { end: { result: { success: false, error: 'invalid_input: path is empty', output: null } } })();
  endR5(); endD5(); endStage();

  // replan 1: replaces the failed step; the new step is renamed r1_<id>
  const endReplan = w.span('replan1', 'root', 'orchestrator.replan', { plan_id: 'plan_2', attempt: 1, failed_steps: ['s2a'] });
  w.span('pci3', 'replan1', 'planner.create_plan_internal', {}, { end: { plan_id: 'plan_3', plan: PLAN3 } })();
  const endD6 = w.span('d6', 'replan1', 'dag.task:files.read', { task_id: 'r1_s2a_fix', capability: 'files.read', tainted_inputs: ['stage_results'] });
  const endR6 = w.span('r6', 'd6', 'task_runner.run:files.read', { task_id: 'r1_s2a_fix', capability: 'files.read', parameters: { path: '/data/pai/logs/a.log' } });
  w.span('x6', 'r6', 'executor.builtin.execute_task', { capability: 'files.read', parameters: { path: '/data/pai/logs/a.log' } }, { end: { result: { text: 'x'.repeat(900) } } })();
  endR6(); endD6(); endReplan();

  const endReply = w.span('reply', 'root', 'orchestrator.chat_reply', {}, { end: { reply: 'done' } });
  w.llm('reply', { model: 'haiku', route: 'chat', prompt: 'You are...', response: 'I listed your logs.', tokens: [900, 40], cost: null });
  endReply();
  endRoot();
  const endStore = w.span('store', 'root', 'orchestrator.store_interaction', {});
  const endRem = w.span('rem', 'store', 'memory.remember_interaction', {}, { end: { episode_id: 'ep-1', quarantined: true, success: true } });
  w.span('sa', 'rem', 'short_term.add', {}, { end: { record_id: 'r-1' } })();
  w.span('ea', 'rem', 'episodic.add', {}, { end: { record_id: 'ep-1' } })();
  w.span('va', 'rem', 'vector_store.add_document', {}, { error: 'chroma unavailable' })();
  w.span('vi', 'rem', 'vector_store.initialize', {}, {})();
  endRem(); endStore();
  return w.events;
}

const ov = buildOverview(bigTrace(), { traceId: 'req1' });
const tool = (id) => ov.tools.find((t) => t.taskId === id);

test('route section: the route decision, how it was made, the strategy', () => {
  assert.equal(ov.route.route, 'act'); assert.equal(ov.route.how, 'llm');
  assert.equal(ov.route.strategy, 'staged'); assert.equal(ov.route.nodeId, 'route'); assert.equal(ov.route.fastChatPath, false);
});

test('planner section: prompt id/version, what it was shown, families left out, the plan it produced (also when written once per trace)', () => {
  assert.equal(ov.planner.length, 2);
  const [p1, p2] = ov.planner;
  assert.equal(p1.promptId, 'planning.goal_decomposition'); assert.equal(p1.promptVersion, 'v1.3.12');
  assert.equal(p1.offeredFrom, 'retrieval'); assert.equal(p1.offeredCount, 5); assert.equal(p1.ofCount, 93);
  assert.deepEqual(p1.hiddenFamilies, ['maps', 'docker']); assert.equal(p1.plan.id, 'plan_1'); assert.equal(p1.valid, true);
  assert.equal(p1.scope, 'initial'); assert.equal(p2.scope, 'stage 2');
  assert.equal(p2.offeredFrom, 'all'); assert.deepEqual(p2.offered, ['files.read', 'chat.reply']);
});

test('tools: input, output, device and plugin of a call that worked', () => {
  const t1 = tool('t1');
  assert.equal(t1.status, TOOL_STATUS.COMPLETED); assert.equal(t1.capability, 'files.list');
  assert.equal(t1.deviceId, 'dev-server'); assert.equal(t1.plugin, 'files_server'); assert.equal(t1.executorId, 'device');
  assert.deepEqual(t1.input, { path: '/data/pai/logs' }); assert.deepEqual(t1.output, { entries: ['a.log', 'b.log'] });
  assert.equal(t1.durationMs, 220); assert.equal(t1.nodeId, 'x1'); assert.deepEqual(t1.authorization, { effect: 'allow', reason: 'granted' });
});

test('tools: a denied step, one waiting for approval, a timeout and a failed one each get their own status', () => {
  const t2 = tool('t2');
  assert.equal(t2.status, TOOL_STATUS.DENIED); assert.match(t2.error, /Authorization denied/); assert.equal(t2.authorization.effect, 'deny');
  const t3 = tool('t3');
  assert.equal(t3.status, TOOL_STATUS.AWAITING); assert.equal(t3.confirmation.outcome, 'waiting'); assert.equal(t3.confirmation.reason, 'writes a note');
  assert.equal(t3.durationMs, null);
  const t4 = tool('t4');
  assert.equal(t4.status, TOOL_STATUS.TIMEOUT); assert.match(t4.error, /timeout|did not respond/);
  const s2a = tool('s2a');
  assert.equal(s2a.status, TOOL_STATUS.FAILED); assert.equal(s2a.error, 'invalid_input: path is empty'); assert.equal(s2a.scope, 'stage 2');
  for (const s of Object.values(TOOL_STATUS)) assert.ok(STATUS_CHIP[s], `chip class for ${s}`);
});

test('tools: a builtin step stores its output directly; the replacement step is attributed to the replan', () => {
  const r = tool('r1_s2a_fix');
  assert.equal(r.status, TOOL_STATUS.COMPLETED); assert.equal(r.scope, 'replan 1');
  assert.equal(r.output.text.length, 900); assert.ok(isLongValue(r.output));
});

test('tasks: one group per planning round, in order, with replans and stages and the not-run marker', () => {
  assert.deepEqual(ov.tasks.map((g) => [g.kind, g.label, g.planId]), [['plan', 'Plan', 'plan_1'], ['stage', 'Stage 2', 'plan_2'], ['replan', 'Replan 1', 'plan_3']]);
  const [g1, g2, g3] = ov.tasks;
  assert.deepEqual(g1.tasks.map((t) => [t.id, t.status]), [['t1', 'completed'], ['t2', 'denied'], ['t3', 'awaiting_confirmation'], ['t4', 'timeout'], ['t5', 'not run']]);
  assert.deepEqual(g1.tasks[1].dependsOn, ['t1']);
  assert.deepEqual(g2.tasks.map((t) => [t.id, t.status]), [['s2a', 'failed']]);
  assert.deepEqual(g3.failedSteps, ['s2a']);
  assert.deepEqual(g3.tasks.map((t) => [t.id, t.plannedId, t.status, t.tainted]), [['r1_s2a_fix', 's2a_fix', 'completed', true]]);
});

test('llm: every model call with purpose, route, tokens, cost, ttft; prompt and response kept as stored', () => {
  assert.deepEqual(ov.llm.map((c) => c.purpose), ['route', 'planner', 'reply']);
  const planner = ov.llm[1];
  assert.equal(planner.route, 'planner'); assert.equal(planner.model, 'sonnet'); assert.equal(planner.provider, 'airouter');
  assert.equal(planner.promptTokens, 3600); assert.equal(planner.completionTokens, 70); assert.equal(planner.costUsd, 0.0079);
  assert.equal(planner.ttftMs, 120); assert.equal(planner.avgTokenMs, 12.5); assert.equal(planner.tokensPerSecond, 40); assert.equal(planner.finishReason, 'stop'); assert.equal(planner.prompt.length, 5000);
  assert.ok(isLongValue(planner.prompt)); assert.ok(!isLongValue(planner.response));
});

test('memory: recall and each store read with counts; writes with quarantine and failures; bookkeeping left out', () => {
  const { reads, writes } = memoryByOp(ov.memory);
  assert.deepEqual(reads.map((r) => [r.name, r.count, r.nested]), [
    ['memory.recall', 6, false], ['short_term.get_recent', 2, true], ['long_term.get_relevant', 1, true], ['episodic.search_text', 0, true],
    ['vector_store.search', 3, true], ['knowledge_graph.query', null, true]]);
  assert.match(reads[0].detail, /semantic 3/); assert.equal(reads[5].detail, 'skipped: unavailable');
  assert.deepEqual(writes.map((r) => [r.name, r.quarantined, !!r.error]), [
    ['memory.remember_interaction', true, false], ['short_term.add', false, false], ['episodic.add', false, false], ['vector_store.add_document', false, true]]);
  assert.ok(!ov.memory.some((m) => m.operation === 'initialize'));
});

test('totals add up the sections', () => {
  const t = ov.totals;
  assert.equal(t.llmCalls, 3); assert.equal(t.promptTokens, 190 + 3600 + 900); assert.equal(t.unpricedCalls, 1);
  assert.ok(Math.abs(t.costUsd - (0.00002 + 0.0079)) < 1e-12);
  assert.equal(t.tools, 6); assert.equal(t.toolsFailed, 3); assert.equal(t.toolsWaiting, 1);
  assert.equal(t.memoryReads, 1); assert.equal(t.memoryWrites, 4); assert.equal(t.quarantined, 1);
  assert.equal(t.tasks, 7); assert.equal(t.replans, 1); assert.equal(t.stages, 1); assert.equal(t.durationMs, 900);
});

// ---- an agent run: its tool calls live in their own execute_action traces (the chain) ----
function agentTrace() {
  const w = writer('agent_run-1');
  const endRoot = w.root('agent.run', { agent_id: 'run-1' });
  const endM = w.span('m1', 'root', 'agent.model_call', { step: 1 });
  w.llm('m1', { model: 'sonnet', route: 'agent', prompt: 'act', response: '{"tool":"files.list"}' });
  endM();
  w.span('tc1', 'root', 'agent.tool_call', { step: 1, tool: 'files.list', call_id: 'run-1:1:aa' })();
  w.span('tc2', 'root', 'agent.tool_call', { step: 2, tool: 'web.search', call_id: 'run-1:2:bb' }, { error: 'TimeoutError' })();
  endRoot();
  return w.events;
}
function callTrace() {
  const w = writer('run-1:1:aa', 1000.05);
  const endRoot = w.root('orchestrator.execute_action', { capability: 'files.list', device_id: 'dev-server' });
  w.span('auth', 'root', 'action.authorize', { capability: 'files.list' }, { end: { builtin: false } })();
  const endSub = w.span('sub', 'root', 'action.submit_task', {});
  const endX = w.span('x', 'sub', 'executor.device.execute_task', { capability: 'files.list', device_id: 'dev-server', plugin_id: 'files_server', parameters: { path: '/tmp/pai' } },
    { end: { result: { success: true, output: { entries: ['n.txt'] } } } });
  w.tool('x', { capability: 'files.list', plugin: 'files_server', device_id: 'dev-server', parameters: { path: '/tmp/pai' }, result: { entries: ['n.txt'] } });
  endX(); endSub(); endRoot();
  return w.events;
}

test('chain: an agent tool call that is linked shows its real input/output from the linked trace; an unlinked one falls back to the agent span', () => {
  const linked = [{ trace_id: 'run-1:1:aa', relation: 'agent_tool_call', parent_trace_id: 'agent_run-1', label: 'agent step 1 · files.list', summary: { status: 'completed', name: 'orchestrator.execute_action' }, events: callTrace() }];
  const o = buildOverview(agentTrace(), { traceId: 'agent_run-1', linked });
  assert.equal(o.tools.length, 2);
  const [a, b] = o.tools;
  assert.equal(a.traceId, 'run-1:1:aa'); assert.equal(a.via, 'agent step 1 · files.list'); assert.deepEqual(a.input, { path: '/tmp/pai' });
  assert.deepEqual(a.output, { entries: ['n.txt'] }); assert.equal(a.status, TOOL_STATUS.COMPLETED); assert.equal(a.deviceId, 'dev-server');
  assert.equal(b.traceId, 'agent_run-1'); assert.equal(b.capability, 'web.search'); assert.equal(b.status, TOOL_STATUS.TIMEOUT); assert.equal(b.input, null);
  assert.equal(o.llm.length, 1); assert.equal(o.llm[0].purpose, 'agent');
  assert.deepEqual(o.links.map((l) => [l.traceId, l.relation]), [['run-1:1:aa', 'agent_tool_call']]); assert.equal(o.totals.linkedTraces, 1);
});

test('chain: a parent agent run is listed as a link but not merged into the sections', () => {
  const o = buildOverview(callTrace(), { traceId: 'run-1:1:aa', linked: [{ trace_id: 'agent_run-1', relation: 'parent_agent_run', parent_trace_id: 'run-1:1:aa', label: 'agent run run-1', summary: {}, events: agentTrace() }] });
  assert.equal(o.tools.length, 1); assert.equal(o.llm.length, 0);
  assert.deepEqual(o.links.map((l) => l.relation), ['parent_agent_run']);
});

// ---- provider auto mode (PAI-BIP-010): the provider.chain span under a builtin tool call ----
function providerTrace() {
  const w = writer('req-maps');
  const endRoot = w.root('orchestrator.run', { user_id: 'u1', goal: 'where is the station' });
  const endR = w.span('r1', 'root', 'task_runner.run:maps.geocode', { task_id: 't1', capability: 'maps.geocode', parameters: { address: 'station' } });
  const endX = w.span('x1', 'r1', 'executor.builtin.execute_task', { capability: 'maps.geocode', parameters: { address: 'station' } },
    { end: { result: { success: true, output: { lat: 1, lng: 2 } } } });
  // google cooling down (skipped), osm failed (rate limited), mapbox answered, here not tried
  w.span('pc1', 'x1', 'provider.chain', { family: 'maps', operation: 'geocode', order: ['google', 'osm', 'mapbox', 'here'] }, { end: {
    answered_by: 'mapbox', total_ms: 812,
    tried: [{ provider: 'osm', failure: 'rate_limited', message: "The 'osm' maps provider is rate limited." }],
    skipped: [{ provider: 'google', state: 'cooling_down', detail: 'skipped after repeated failures until 2026-12-15T10:00:00+00:00' }] } })();
  endX(); endR();
  // a second chain in the same trace but outside any tool call (pinned to one provider, none answered)
  w.span('pc2', 'root', 'provider.chain', { family: 'web_search', operation: 'search', order: ['brave'], pinned: true },
    { end: { skipped: [{ provider: 'brave', state: 'missing_key' }] }, error: 'WebSearchError: not ready' })();
  endRoot();
  return w.events;
}

test('providers: each provider of a chain shows skipped, failed (with the kind), answered or not tried, under its tool call', () => {
  const o = buildOverview(providerTrace(), { traceId: 'req-maps' });
  assert.equal(o.tools.length, 1);
  const [chain] = o.tools[0].providers;
  assert.equal(chain.family, 'maps'); assert.equal(chain.operation, 'geocode'); assert.equal(chain.answeredBy, 'mapbox');
  assert.equal(chain.outcome, 'answered'); assert.equal(chain.totalMs, 812); assert.equal(chain.nodeId, 'pc1');
  assert.deepEqual(chain.steps.map((s) => [s.provider, s.result]), [
    ['google', PROVIDER_STEP.SKIPPED], ['osm', PROVIDER_STEP.FAILED], ['mapbox', PROVIDER_STEP.ANSWERED], ['here', PROVIDER_STEP.NOT_TRIED]]);
  assert.equal(chain.steps[0].state, 'cooling_down'); assert.match(chain.steps[0].detail, /repeated failures/);
  assert.equal(chain.steps[1].failure, 'rate_limited'); assert.equal(chain.steps[1].message, "The 'osm' maps provider is rate limited.");
  // every chain of the trace, with the tool call it ran under (null outside every tool call)
  assert.deepEqual(o.providers.map((p) => [p.nodeId, p.tool, p.outcome]), [['pc1', 'maps.geocode', 'answered'], ['pc2', null, 'none answered']]);
  const pinned = o.providers[1];
  assert.equal(pinned.pinned, true); assert.deepEqual(pinned.steps.map((s) => [s.provider, s.result, s.state]), [['brave', PROVIDER_STEP.SKIPPED, 'missing_key']]);
  assert.equal(pinned.error, 'WebSearchError: not ready');
  assert.equal(o.totals.providerChains, 2); assert.equal(o.totals.providerFailures, 1); assert.equal(o.totals.providerSkips, 2);
  assert.equal(o.totals.providerUnanswered, 1);
});

test('providers: a chain stopped by a request error, and odd attributes, never throw', () => {
  const w = writer('req-x');
  const endRoot = w.root('orchestrator.run', {});
  w.span('pc', 'root', 'provider.chain', { family: 'maps', operation: 'geocode', order: 'not-a-list' }, { end: { answered_by: 'osm', stopped_on: 'bad_request', tried: [null, 3, { provider: 'x' }], skipped: 'nope' } })();
  endRoot();
  const [c] = buildOverview(w.events).providers;
  assert.equal(c.outcome, 'stopped');
  assert.deepEqual(c.steps.map((s) => [s.provider, s.result, s.failure]), [['x', PROVIDER_STEP.FAILED, null], ['osm', PROVIDER_STEP.STOPPED, 'bad_request']]);
  assert.deepEqual(buildOverview(providerTrace()).tools[0].providers.length, 1);
});

test('chain: requests that follow one up (answer, correction, try again, resume) are listed, never merged', () => {
  const linked = [
    { trace_id: 'asked', relation: 'follows_up', follow_up: 'answer', parent_trace_id: 'req1', label: 'request whose question this answers · asked', summary: { status: 'completed' }, events: agentTrace() },
    { trace_id: 'again', relation: 'followed_up_by', follow_up: 'retry', parent_trace_id: 'req1', label: 'try again · again', summary: { status: 'failed' }, events: callTrace() },
  ];
  const base = buildOverview(bigTrace(), { traceId: 'req1' });
  const o = buildOverview(bigTrace(), { traceId: 'req1', linked });
  assert.equal(o.tools.length, base.tools.length); assert.equal(o.llm.length, base.llm.length);
  assert.deepEqual(o.links.map((l) => [l.traceId, l.relation, l.followUp, l.status]), [['asked', 'follows_up', 'answer', 'completed'], ['again', 'followed_up_by', 'retry', 'failed']]);
});

test('empty and odd input never throws', () => {
  const o = buildOverview([]);
  assert.equal(o.route, null); assert.deepEqual([o.tools, o.llm, o.memory, o.tasks, o.planner], [[], [], [], [], []]);
  assert.equal(o.totals.tools, 0);
  assert.doesNotThrow(() => buildOverview(null, { linked: [null, { relation: 'agent_tool_call' }] }));
});

test('value sizes', () => {
  assert.equal(valueSize(null), 0); assert.equal(valueSize('abc'), 3); assert.equal(valueSize({ a: 1 }), 7);
  assert.ok(isLongValue('x'.repeat(LONG_VALUE_CHARS + 1))); assert.ok(!isLongValue('x'.repeat(LONG_VALUE_CHARS)));
  assert.deepEqual(offeredFamilies(['web.search', 'files.read', 'files.list']).map((g) => g.family), ['files', 'web']);
});
