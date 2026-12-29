// Pure logic (no DOM) for the Traces "Overview": what one request did, at a glance, from the spans the runtime already
// writes. Input: the trace's events (and the events of the traces linked to it, e.g. an agent's tool calls, which the
// orchestrator traces under their own id). Output: {route, planner, tasks, tools, providers, llm, memory, links, totals}; every row
// carries {traceId, nodeId} so the view can open its span in the tree. Values are shown exactly as the trace stores
// them (parameters and results were masked by the executors when recorded); nothing here fetches or re-reads anything.
import { buildFlatTree, llmTiming } from './trace_tree.js';
import { buildLatency } from './trace_latency_model.js';
import { selectionSteps } from './tool_selection_model.js';

/** Status of a tool call / task row. */
export const TOOL_STATUS = Object.freeze({
  COMPLETED: 'completed', FAILED: 'failed', DENIED: 'denied', AWAITING: 'awaiting_confirmation',
  TIMEOUT: 'timeout', RUNNING: 'running', CANCELLED: 'cancelled', NOT_RUN: 'not run',
});
/** Chip class for each status (the existing `.chip.<class>` colours). */
export const STATUS_CHIP = Object.freeze({
  completed: 'completed', failed: 'failed', denied: 'failed', timeout: 'failed', awaiting_confirmation: 'paused',
  running: 'running', cancelled: 'cancelled', 'not run': 'skipped',
});
/** What happened to one provider of a `provider.chain` span (provider auto mode, PAI-BIP-010). */
export const PROVIDER_STEP = Object.freeze({
  ANSWERED: 'answered', STOPPED: 'stopped', FAILED: 'failed', SKIPPED: 'skipped', NOT_TRIED: 'not tried',
});
/** Relations of linked traces that are other requests (or a parent run): listed as links, never merged into the sections. */
export const LISTED_ONLY_RELATIONS = new Set(['parent_agent_run', 'follows_up', 'followed_up_by']);
/** Values longer than this (characters of their text) start collapsed, with their size shown. */
export const LONG_VALUE_CHARS = 400;

const MEMORY_STORES = new Set(['short_term', 'long_term', 'episodic', 'vector_store', 'procedural', 'knowledge_graph', 'memory']);
const MEMORY_WRITE_OPS = new Set(['add', 'add_document', 'add_entity', 'add_relationship', 'add_workflow', 'set_preference',
  'set_importance', 'remember_interaction', 'consolidate', 'delete', 'delete_many', 'delete_by_metadata', 'clear']);
const MEMORY_READ_OPS = new Set(['get', 'get_recent', 'get_relevant', 'get_preference', 'get_preference_record', 'get_by_metadata',
  'search', 'search_text', 'retrieve', 'query', 'recall']);
const EXECUTOR_SPAN = /^executor\.[a-z_]+\.execute_task$/;
const PROVIDER_CHAIN_SPAN = 'provider.chain';
const SCOPE_SPANS = new Set(['orchestrator.stage', 'orchestrator.replan']);
const LLM_PURPOSE = {
  'orchestrator.route': 'route', 'decomposer.decompose': 'planner', 'orchestrator.chat_reply': 'reply', 'agent.model_call': 'agent',
  'capability_selector.select': 'capability selection', 'capability_selector.families': 'capability selection',
};
const TIMEOUT_TEXT = /timed? ?out|did not respond in|timeout/i;
const DENIED_TEXT = /authorization denied|denied by the user|permission denied|not allowed/i;

const num = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null);
const isEnded = (n) => (n.rawEvents || []).some((e) => e.kind === 'span.end' || e.kind === 'trace.end');
const present = (v) => v !== undefined && v !== null && !(typeof v === 'object' && !Array.isArray(v) && !Object.keys(v).length);
const first = (...vals) => vals.find(present);

/** Characters of the value's text (a string's length, else its JSON): how big a collapsed value is. */
export function valueSize(value) {
  if (value == null) return 0;
  if (typeof value === 'string') return value.length;
  try { return JSON.stringify(value).length; } catch { return 0; }
}
/** True when a value should start collapsed (long text, or a large object). */
export const isLongValue = (value) => valueSize(value) > LONG_VALUE_CHARS;

/** Text of an error that may be a string or an `error_view` object. */
function errorText(err) {
  if (!present(err)) return null;
  if (typeof err === 'string') return err;
  if (typeof err === 'object' && err.message) return `${err.type ? `${err.type}: ` : ''}${err.message}`;
  return String(err);
}

/** Index of one trace: nodes by id, children, ancestors, and lookups the sections share. */
function indexTrace(events, traceId) {
  const flat = buildFlatTree(events || []);
  const nodes = flat.map((e) => e.node);
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const parent = (n) => (n && n.parentId ? byId.get(n.parentId) || null : null);
  const ancestors = (n) => { const out = []; let p = parent(n); while (p) { out.push(p); p = parent(p); } return out; };
  const descendants = (n) => { const out = []; const walk = (x) => x.children.forEach((c) => { out.push(c); walk(c); }); walk(n); return out; };
  // `set_attribute_once` writes a big value (plan, capabilities) once per trace; later spans point at it.
  const attr = (n, key) => {
    const a = n?.attributes || {};
    if (a[key] != null) return a[key];
    const ref = a[`${key}_same_as_span`];
    return ref ? byId.get(ref)?.attributes?.[key] ?? null : null;
  };
  // The stage / replan a span belongs to: its nearest orchestrator.stage / orchestrator.replan ancestor, else 'root'.
  const scopeOf = (n) => ancestors(n).find((p) => SCOPE_SPANS.has(p.name)) || null;
  return { traceId, flat, nodes, byId, parent, ancestors, descendants, attr, scopeOf };
}

function scopeLabel(scope) {
  if (!scope) return 'initial';
  const a = scope.attributes || {};
  return scope.name === 'orchestrator.replan' ? `replan ${num(a.attempt) ?? ''}`.trim() : `stage ${num(a.stage) ?? ''}`.trim();
}

/** Route decision (orchestrator.route), strategy (orchestrator.strategy), fast chat path. Null when none ran. */
function routeSection(ix) {
  const route = ix.nodes.find((n) => n.name === 'orchestrator.route');
  const strategy = ix.nodes.find((n) => n.name === 'orchestrator.strategy');
  const planner = ix.nodes.find((n) => n.name === 'orchestrator.planner');
  if (!route && !strategy && !planner) return null;
  const ra = route?.attributes || {}; const sa = strategy?.attributes || {}; const pa = planner?.attributes || {};
  return {
    traceId: ix.traceId, nodeId: route?.id || strategy?.id || planner?.id,
    route: ra.route ?? null, how: ra.how ?? null, durationMs: route ? route.duration_ms : null,
    strategy: sa.strategy ?? pa.strategy ?? null, strategyChosenBy: sa.chosen_by ?? null, strategyReason: sa.reason ?? null,
    strategyNodeId: strategy?.id || null, fastChatPath: pa.fast_chat_path === true,
    hierarchicalFallback: pa.hierarchical_fallback ?? null, superseded: pa.superseded === true,
  };
}

/** One row per planner model call (decomposer.decompose): prompt, what it was shown, what it produced. */
function plannerSection(ix) {
  return ix.nodes.filter((n) => n.name === 'decomposer.decompose').map((n) => {
    const a = n.attributes || {};
    const planNode = ix.ancestors(n).find((p) => p.name === 'planner.create_plan_internal');
    const verify = planNode ? ix.descendants(planNode).find((d) => d.name === 'planner.verify') : null;
    const shownIds = Array.isArray(a.retrieval_shown_ids) ? a.retrieval_shown_ids.map(String) : null;
    const all = ix.attr(n, 'capabilities');
    const offered = shownIds || (Array.isArray(all) ? all.map(String) : []);
    return {
      traceId: ix.traceId, nodeId: n.id, scope: scopeLabel(ix.scopeOf(n)), isRetry: a.is_retry === true,
      promptId: a['prompt.id'] ?? null, promptVersion: a['prompt.version'] ?? null, promptSha: a['prompt.sha256'] ?? null,
      selection: selectionSteps(ix.descendants(n).find((d) => d.name === 'capability_selector.select')?.attributes),
      retrieval: a.retrieval ?? null, retrievalBy: a.retrieval_by ?? null,
      offered, offeredFrom: shownIds ? 'retrieval' : 'all', offeredCount: offered.length,
      ofCount: num(a.retrieval_of) ?? num(a.capability_count) ?? (offered.length || null),
      hiddenFamilies: Array.isArray(a.retrieval_hidden_families) ? a.retrieval_hidden_families.map(String) : [],
      onlyCapabilities: Array.isArray(a.only_capabilities) ? a.only_capabilities.map(String) : null,
      taskCount: num(a.task_count), taskIds: Array.isArray(a.task_ids) ? a.task_ids : [], llmMs: num(a.llm_ms),
      finishReason: a.finish_reason ?? null, response: ix.attr(n, 'response'),
      plan: planNode ? ix.attr(planNode, 'plan') : null, planId: planNode?.attributes?.plan_id ?? null,
      valid: verify ? verify.attributes?.valid ?? null : null, error: errorText(n.error),
      durationMs: n.duration_ms,
    };
  });
}

/** Normalise an executor result: a `task_result_view` ({success, error, output, ...}) or the bare output. */
function splitResult(rv) {
  if (rv && typeof rv === 'object' && !Array.isArray(rv) && 'success' in rv && ('output' in rv || 'error' in rv)) {
    return { output: rv.output, error: rv.success === false ? rv.error || 'failed' : null, success: rv.success, view: rv };
  }
  return { output: rv, error: null, success: null, view: null };
}

/** Status of a tool call from what its spans recorded. */
function toolStatus({ ended, error, authEffect, confirm, timedOut, success }) {
  const confirmOutcome = confirm?.attributes?.outcome;
  if (String(authEffect || '').toLowerCase() === 'deny' || (error && DENIED_TEXT.test(error))) return TOOL_STATUS.DENIED;
  if (confirm && (confirm.error || confirmOutcome === 'denied')) return /cancel/i.test(confirm.error || '') ? TOOL_STATUS.CANCELLED : TOOL_STATUS.DENIED;
  if (confirmOutcome === 'cancelled') return TOOL_STATUS.CANCELLED;
  if (confirm && (!isEnded(confirm) || confirmOutcome === 'waiting') && !error) return TOOL_STATUS.AWAITING;
  if (timedOut || (error && TIMEOUT_TEXT.test(error))) return TOOL_STATUS.TIMEOUT;
  if (error && /cancel/i.test(error)) return TOOL_STATUS.CANCELLED;
  if (error || success === false) return TOOL_STATUS.FAILED;
  if (!ended) return TOOL_STATUS.RUNNING;
  return TOOL_STATUS.COMPLETED;
}

const listOf = (v) => (Array.isArray(v) ? v.filter((x) => x && typeof x === 'object') : []);
const textOr = (v, fallback = null) => (v == null || v === '' ? fallback : String(v));

/**
 * One `provider.chain` span (`pai_providers.chain.ProviderChain.run` / `run_on`): the providers in the order they were
 * considered, each with what happened to it. Built only from the span's stored attributes (`order`, `tried`, `skipped`,
 * `answered_by`, `stopped_on`, `pinned`, `total_ms`): a provider after the one that answered, or after the time budget
 * ran out, was not tried.
 */
function providerChain(ix, n) {
  const a = n.attributes || {};
  const tried = listOf(a.tried).map((t) => ({ provider: textOr(t.provider, '?'), failure: textOr(t.failure), message: textOr(t.message) }));
  const skipped = listOf(a.skipped).map((t) => ({ provider: textOr(t.provider, '?'), state: textOr(t.state), detail: textOr(t.detail) }));
  const answeredBy = textOr(a.answered_by); const stoppedOn = textOr(a.stopped_on);
  const order = Array.isArray(a.order) ? a.order.map((p) => String(p)) : [];
  const names = [...order];
  for (const p of [...skipped.map((x) => x.provider), ...tried.map((x) => x.provider), answeredBy]) if (p && !names.includes(p)) names.push(p);
  const steps = names.map((provider) => {
    const skip = skipped.find((x) => x.provider === provider);
    if (skip) return { provider, result: PROVIDER_STEP.SKIPPED, state: skip.state, detail: skip.detail, failure: null, message: null };
    const fail = tried.find((x) => x.provider === provider);
    if (fail) return { provider, result: PROVIDER_STEP.FAILED, state: null, detail: null, failure: fail.failure, message: fail.message };
    if (provider === answeredBy) {
      return { provider, result: stoppedOn ? PROVIDER_STEP.STOPPED : PROVIDER_STEP.ANSWERED, state: null, detail: null, failure: stoppedOn, message: null };
    }
    return { provider, result: PROVIDER_STEP.NOT_TRIED, state: null, detail: null, failure: null, message: null };
  });
  const ended = isEnded(n);
  const error = errorText(n.error);
  let outcome = 'running';
  if (answeredBy) outcome = stoppedOn ? 'stopped' : 'answered';
  else if (ended) outcome = 'none answered';
  return {
    traceId: ix.traceId, nodeId: n.id, startTs: n.startTs, family: textOr(a.family), operation: textOr(a.operation), pinned: a.pinned === true,
    answeredBy, stoppedOn, outcome, steps, failed: tried.length, skipped: skipped.length, totalMs: num(a.total_ms) ?? (ended ? num(n.duration_ms) : null), error,
  };
}

/** One tool row for an anchor span: task_runner.run:*, an orchestrator.execute_action trace root, or a lone executor span. */
function toolRow(ix, anchor) {
  const desc = ix.descendants(anchor);
  const execs = [anchor, ...desc].filter((d) => EXECUTOR_SPAN.test(d.name));
  const exec = execs[execs.length - 1] || null;
  const auth = desc.find((d) => d.name === 'task_runner.authorize' || d.name === 'action.authorize');
  const confirms = desc.filter((d) => d.name === 'task.confirm');
  const confirm = confirms[confirms.length - 1] || null;
  const tools = [anchor, ...desc].filter((d) => d.kind === 'tool');
  const toolCall = tools.find((t) => present(t.attributes?.call?.parameters));
  const toolResults = tools.filter((t) => !t.incomplete);
  const toolRes = toolResults[toolResults.length - 1] || null;
  const submit = desc.find((d) => d.name === 'task_runner.submit_task' || d.name === 'action.submit_task');
  const parent = ix.parent(anchor);
  const dag = parent && parent.name.startsWith('dag.task:') ? parent : null;
  const a = anchor.attributes || {}; const ea = exec?.attributes || {};
  const capability = first(a.capability, ea.capability, anchor.name.includes(':') ? anchor.name.slice(anchor.name.indexOf(':') + 1) : null,
    toolRes?.attributes?.call?.capability) || '(unknown)';

  let picked = { output: undefined, error: null, success: null, view: null };
  if (exec && ea.result !== undefined) picked = splitResult(ea.result);
  else if (toolRes && toolRes.attributes?.result?.result !== undefined) picked = { ...splitResult(toolRes.attributes.result.result), error: errorText(toolRes.error) };
  else if (dag && dag.attributes?.result !== undefined) picked = splitResult(dag.attributes.result);
  else if (submit && submit.attributes?.result !== undefined) picked = splitResult(submit.attributes.result);

  const ended = anchor.kind === 'trace.start' ? isEnded(anchor) : isEnded(anchor) && (!exec || isEnded(exec));
  const error = errorText(first(anchor.error, exec?.error, picked.error, toolRes?.error, dag?.error, dag?.attributes?.error_detail));
  const authEffect = auth?.attributes?.effect ?? null;
  const status = toolStatus({ ended, error, authEffect, confirm, timedOut: ea.cancel_sent_on_timeout === true, success: picked.success });
  const view = picked.view || {};
  const providers = [anchor, ...desc].filter((d) => d.name === PROVIDER_CHAIN_SPAN).map((d) => providerChain(ix, d));
  return {
    traceId: ix.traceId, nodeId: (exec && exec !== anchor ? exec.id : anchor.id), anchorNodeId: anchor.id, startTs: anchor.startTs,
    taskId: first(a.task_id, dag?.attributes?.task_id) ?? null, capability,
    plugin: first(a.plugin_id, ea.plugin_id, toolCall?.attributes?.call?.plugin, toolRes?.attributes?.call?.plugin, a.plugin) ?? null,
    deviceId: first(a.device_id, ea.device_id, toolCall?.attributes?.call?.device_id, view.device_id) ?? null,
    executorId: first(a.executor_id, view.executor_id) ?? null,
    input: first(a.parameters, ea.parameters, toolCall?.attributes?.call?.parameters, dag?.attributes?.task?.parameters) ?? null,
    output: picked.output === undefined ? null : picked.output,
    outputDescriptor: view.output_descriptor ?? null,
    error, status, durationMs: ended ? anchor.duration_ms : null,
    authorization: auth ? { effect: authEffect, reason: auth.attributes?.reason ?? null } : null,
    confirmation: confirm ? { outcome: confirm.attributes?.outcome ?? (isEnded(confirm) ? null : 'waiting'), reason: confirm.attributes?.reason || null,
      waitMs: num(confirm.attributes?.wait_ms), nodeId: confirm.id } : null,
    attempts: execs.length, scope: scopeLabel(ix.scopeOf(anchor)), dagNodeId: dag?.id || null, via: null, providers,
  };
}

function toolsSection(ix, linkedCallIds) {
  const anchors = ix.nodes.filter((n) => n.name.startsWith('task_runner.run:') || (n.kind === 'trace.start' && n.name === 'orchestrator.execute_action'));
  const covered = new Set(anchors.flatMap((a) => [a.id, ...ix.descendants(a).map((d) => d.id)]));
  // An executor span that ran outside any task runner (a scheduled action, a test harness) is a tool call of its own.
  for (const n of ix.nodes) if (EXECUTOR_SPAN.test(n.name) && !covered.has(n.id)) { anchors.push(n); ix.descendants(n).forEach((d) => covered.add(d.id)); covered.add(n.id); }
  const rows = anchors.map((a) => toolRow(ix, a));
  // A tool event outside every span above (a device message sent directly): still a call worth seeing.
  for (const n of ix.nodes) {
    if (n.kind !== 'tool' || covered.has(n.id)) continue;
    const call = n.attributes?.call || {}; const res = n.attributes?.result || {};
    const error = errorText(n.error);
    rows.push({ traceId: ix.traceId, nodeId: n.id, anchorNodeId: n.id, startTs: n.startTs, taskId: null, capability: call.capability || res.capability || n.name.replace(/^tool:/, ''),
      plugin: call.plugin || res.plugin || null, deviceId: call.device_id || res.device_id || null, executorId: null, input: present(call.parameters) ? call.parameters : null,
      output: res.result ?? null, outputDescriptor: null, error, status: toolStatus({ ended: !n.incomplete, error }), durationMs: n.incomplete ? null : n.duration_ms,
      authorization: null, confirmation: null, attempts: 1, scope: scopeLabel(ix.scopeOf(n)), dagNodeId: null, via: null, providers: [] });
  }
  // An agent's tool call is traced by the orchestrator under its own id (`call_id`): when that trace is not linked
  // in, the agent span is all there is (tool name, step, how it ended).
  for (const n of ix.nodes) {
    if (n.name !== 'agent.tool_call') continue;
    const a = n.attributes || {};
    if (a.call_id && linkedCallIds.has(a.call_id)) continue;
    const error = errorText(n.error);
    rows.push({ traceId: ix.traceId, nodeId: n.id, anchorNodeId: n.id, startTs: n.startTs, taskId: null, capability: a.tool || '(unknown)', plugin: null, deviceId: null,
      executorId: null, input: null, output: null, outputDescriptor: null, error, status: toolStatus({ ended: isEnded(n), error }),
      durationMs: isEnded(n) ? n.duration_ms : null, authorization: null, confirmation: null, attempts: 1, scope: scopeLabel(null), dagNodeId: null,
      via: `agent step ${a.step ?? '?'}`, callId: a.call_id || null, providers: [] });
  }
  return rows;
}

/** The plan(s) of the request, one group per planning round (initial plan, each stage, each replan), in order. */
function tasksSection(ix, tools) {
  const byDag = new Map(tools.filter((t) => t.dagNodeId).map((t) => [t.dagNodeId, t]));
  const dags = ix.nodes.filter((n) => n.name.startsWith('dag.task:'));
  const scopes = [null, ...ix.nodes.filter((n) => SCOPE_SPANS.has(n.name))];
  const groups = [];
  for (const scope of scopes) {
    const inScope = (n) => (ix.scopeOf(n) || null) === scope;
    let plan = null; let planNodeId = null;
    if (scope && scope.name === 'orchestrator.stage') { plan = ix.attr(scope, 'plan'); planNodeId = scope.id; }
    if (!plan) {
      const candidates = scope ? [] : ix.nodes.filter((n) => n.name === 'orchestrator.planner' && ix.attr(n, 'plan'));
      const internals = ix.nodes.filter((n) => n.name === 'planner.create_plan_internal' && inScope(n) && ix.attr(n, 'plan'));
      const src = candidates[0] || internals[internals.length - 1];
      if (src) { plan = ix.attr(src, 'plan'); planNodeId = src.id; }
    }
    const scopeDags = dags.filter(inScope);
    if (!plan && !scopeDags.length) continue;
    const sa = scope?.attributes || {};
    const kind = !scope ? 'plan' : scope.name === 'orchestrator.replan' ? 'replan' : 'stage';
    const prefix = kind === 'replan' ? `r${sa.attempt ?? ''}_` : '';
    const used = new Set();
    const chat = ix.nodes.find((n) => n.name === 'orchestrator.chat_reply' && inScope(n));
    const rowFor = (spec, dag) => {
      const tool = dag ? byDag.get(dag.id) : null;
      const isChat = spec?.capability === 'chat.reply';
      let status = TOOL_STATUS.NOT_RUN; let nodeId = null; let durationMs = null; let error = null;
      if (tool) ({ status, nodeId, durationMs, error } = tool);
      else if (dag) { error = errorText(dag.error); status = toolStatus({ ended: isEnded(dag), error }); nodeId = dag.id; durationMs = isEnded(dag) ? dag.duration_ms : null; }
      else if (isChat && chat) { error = errorText(chat.error); status = toolStatus({ ended: isEnded(chat), error }); nodeId = chat.id; durationMs = isEnded(chat) ? chat.duration_ms : null; }
      return { traceId: ix.traceId, id: dag?.attributes?.task_id ?? spec?.id ?? '?', plannedId: spec?.id ?? null, capability: spec?.capability ?? dag?.attributes?.capability ?? '(unknown)',
        dependsOn: spec?.depends_on || dag?.attributes?.task?.depends_on || [], status, nodeId, durationMs, error, planned: !!spec,
        tainted: Array.isArray(dag?.attributes?.tainted_inputs) && dag.attributes.tainted_inputs.length > 0 };
    };
    const rows = [];
    for (const spec of plan?.tasks || []) {
      const dag = scopeDags.find((d) => !used.has(d.id) && (d.attributes?.task_id === spec.id || d.attributes?.task_id === `${prefix}${spec.id}`));
      if (dag) used.add(dag.id);
      rows.push(rowFor(spec, dag));
    }
    for (const dag of scopeDags) if (!used.has(dag.id)) rows.push(rowFor(null, dag));   // ran but not in the recorded plan
    groups.push({
      traceId: ix.traceId, kind, label: kind === 'plan' ? 'Plan' : scopeLabel(scope).replace(/^./, (c) => c.toUpperCase()),
      planId: plan?.id ?? sa.plan_id ?? null, planNodeId, scopeNodeId: scope?.id || null, startTs: scope ? scope.startTs : (ix.nodes[0]?.startTs ?? 0),
      failedSteps: Array.isArray(sa.failed_steps) ? sa.failed_steps : [], outcome: sa.outcome ?? null, error: errorText(scope?.error),
      verificationIssues: Array.isArray(plan?.verification_issues) ? plan.verification_issues : [], tasks: rows,
    });
  }
  return groups.sort((x, y) => x.startTs - y.startTs);
}

/** Every provider chain of the trace; `tool` names the tool call it ran under (null: outside every tool call). */
function providersSection(ix, tools) {
  const owner = new Map();
  for (const t of tools) if (t.traceId === ix.traceId) for (const c of t.providers) owner.set(c.nodeId, t);
  return ix.nodes.filter((n) => n.name === PROVIDER_CHAIN_SPAN).map((n) => {
    const t = owner.get(n.id);
    return { ...providerChain(ix, n), tool: t ? t.capability : null, toolNodeId: t ? t.nodeId : null };
  });
}

/** Every model call: route, provider/model, tokens, cost, latency, prompt and response. */
function llmSection(ix) {
  return ix.nodes.filter((n) => n.kind === 'llm').map((n) => {
    const req = n.attributes?.request || {}; const res = n.attributes?.response || {};
    const usage = res.usage || {};
    const caller = ix.ancestors(n).find((p) => !p.name.startsWith('router.'));
    const routerSpan = ix.ancestors(n).find((p) => p.name.startsWith('router.'));
    const error = errorText(n.error);
    return {
      traceId: ix.traceId, nodeId: n.id, startTs: n.startTs, caller: caller?.name ?? null,
      purpose: caller ? LLM_PURPOSE[caller.name] || (caller.name.startsWith('capability_selector.') ? 'capability selection' : caller.name) : null,
      scope: scopeLabel(ix.scopeOf(n)),
      route: first(res.route, req.route, routerSpan?.attributes?.route) ?? null,
      provider: first(res.provider, req.provider) ?? null, model: first(res.model, req.model) ?? null,
      promptTokens: num(res.prompt_tokens) ?? num(usage.prompt_tokens), completionTokens: num(res.completion_tokens) ?? num(usage.completion_tokens),
      totalTokens: num(res.total_tokens) ?? num(usage.total_tokens), costUsd: num(res.cost_usd), costSource: res.cost_source ?? null,
      durationMs: n.incomplete ? null : n.duration_ms, ...llmTiming(res), finishReason: res.finish_reason ?? null, retries: num(res.retries),
      prompt: first(req.prompt, res.prompt) ?? null, response: res.response ?? null, error,
      status: error ? TOOL_STATUS.FAILED : n.incomplete ? TOOL_STATUS.RUNNING : TOOL_STATUS.COMPLETED,
    };
  });
}

/** Memory reads (recall and each store read) and writes (remember_interaction, *.add, ...), with counts. */
function memorySection(ix) {
  const rows = [];
  for (const n of ix.nodes) {
    if (n.kind === 'llm' || n.kind === 'tool') continue;
    const dot = n.name.indexOf('.');
    if (dot < 0) continue;
    const store = n.name.slice(0, dot); const op = n.name.slice(dot + 1);
    if (!MEMORY_STORES.has(store)) continue;
    const isWrite = MEMORY_WRITE_OPS.has(op); const isRead = MEMORY_READ_OPS.has(op);
    if (!isWrite && !isRead) continue;   // initialize / shutdown / bookkeeping
    const a = n.attributes || {};
    let count = num(a.result_count) ?? num(a.returned) ?? num(a.row_count);
    let detail = null;
    if (a.counts && typeof a.counts === 'object') {
      count = Object.values(a.counts).reduce((s, v) => s + (num(v) || 0), 0);
      detail = Object.entries(a.counts).map(([k, v]) => `${k} ${v}`).join(', ');
    }
    if (isWrite && count == null) count = num(a.removed) ?? (a.record_id || a.document_id || a.episode_id || a.success === true ? 1 : null);
    if (a.skipped) detail = `skipped: ${a.skipped}`;
    if (a.found != null && count == null) count = a.found ? 1 : 0;
    const error = errorText(n.error);
    const parent = ix.parent(n);
    rows.push({
      traceId: ix.traceId, nodeId: n.id, startTs: n.startTs, op: isWrite ? 'write' : 'read', store, operation: op, name: n.name, count, detail,
      quarantined: a.quarantined === true, wasUpdate: a.was_update === true, durationMs: isEnded(n) ? n.duration_ms : null, error,
      nested: !!parent && MEMORY_STORES.has(parent.name.split('.')[0]) && parent.name !== n.name,
      caller: parent && !MEMORY_STORES.has(parent.name.split('.')[0]) ? parent.name : null,
    });
  }
  return rows;
}

function classify(events, traceId, linkedCallIds) {
  const ix = indexTrace(events, traceId);
  const tools = toolsSection(ix, linkedCallIds);
  return { ix, route: routeSection(ix), planner: plannerSection(ix), tasks: tasksSection(ix, tools), tools, providers: providersSection(ix, tools),
    llm: llmSection(ix), memory: memorySection(ix) };
}

function totalsOf({ tools, providers, llm, memory, tasks }, rootDurationMs, linkCount) {
  const sum = (rows, key) => rows.reduce((s, r) => s + (num(r[key]) || 0), 0);
  const bad = new Set([TOOL_STATUS.FAILED, TOOL_STATUS.DENIED, TOOL_STATUS.TIMEOUT, TOOL_STATUS.CANCELLED]);
  return {
    durationMs: rootDurationMs, llmCalls: llm.length, promptTokens: sum(llm, 'promptTokens'), completionTokens: sum(llm, 'completionTokens'),
    tokens: sum(llm, 'totalTokens') || sum(llm, 'promptTokens') + sum(llm, 'completionTokens'), costUsd: sum(llm, 'costUsd'),
    unpricedCalls: llm.filter((r) => r.costUsd == null && !r.error).length, llmMs: sum(llm, 'durationMs'),
    tools: tools.length, toolsFailed: tools.filter((t) => bad.has(t.status)).length, toolsWaiting: tools.filter((t) => t.status === TOOL_STATUS.AWAITING).length,
    memoryReads: memory.filter((m) => m.op === 'read' && !m.nested).length, memoryWrites: memory.filter((m) => m.op === 'write').length,
    quarantined: memory.filter((m) => m.quarantined).length,
    providerChains: providers.length, providerFailures: sum(providers, 'failed'), providerSkips: sum(providers, 'skipped'),
    providerUnanswered: providers.filter((p) => p.outcome === 'none answered').length,
    tasks: tasks.reduce((s, g) => s + g.tasks.length, 0), planRounds: tasks.length,
    replans: tasks.filter((g) => g.kind === 'replan').length, stages: tasks.filter((g) => g.kind === 'stage').length, linkedTraces: linkCount,
  };
}

/**
 * The overview of one trace.
 * @param {Array} events  the trace's events (GET /system/traces/{id})
 * @param {{traceId?: string, linked?: Array<{trace_id, relation, parent_trace_id, via_span_id, label, events}>}} opts
 *   linked traces (GET /system/traces/{id}/chain): child traces (an agent's tool calls, an agent run this request
 *   started) are merged into the sections, each row keeping its own traceId; a parent agent run and other requests
 *   (`follows_up` / `followed_up_by`: a question's answer, a resume, a "try again") are only listed in `links`.
 */
export function buildOverview(events, { traceId = null, linked = [] } = {}) {
  const children = (linked || []).filter((l) => l && !LISTED_ONLY_RELATIONS.has(l.relation) && Array.isArray(l.events));
  const callIds = new Set(children.filter((l) => l.relation === 'agent_tool_call').map((l) => l.trace_id));
  const main = classify(events, traceId, callIds);
  const out = { route: main.route, planner: [...main.planner], tasks: [...main.tasks], tools: [...main.tools], providers: [...main.providers], llm: [...main.llm],
    memory: [...main.memory] };
  for (const link of children) {
    const c = classify(link.events, link.trace_id, callIds);
    const via = link.label || link.relation;
    for (const key of ['planner', 'tasks', 'tools', 'providers', 'llm', 'memory']) out[key].push(...c[key].map((r) => ({ ...r, via: r.via ? `${via} · ${r.via}` : via })));
  }
  const byTime = (x, y) => (x.startTs ?? 0) - (y.startTs ?? 0);
  out.tools.sort(byTime); out.providers.sort(byTime); out.llm.sort(byTime); out.memory.sort(byTime);
  const root = main.ix.nodes.find((n) => n.kind === 'trace.start') || main.ix.nodes[0];
  const links = (linked || []).filter(Boolean).map((l) => ({ traceId: l.trace_id, relation: l.relation, label: l.label || l.relation, parentTraceId: l.parent_trace_id ?? null,
    status: l.summary?.status ?? null, name: l.summary?.name ?? null, followUp: l.follow_up ?? null }));
  return { ...out, traceId, latency: buildLatency(events), links, totals: totalsOf(out, root ? (isEnded(root) ? root.duration_ms : null) : null, links.length) };
}

/** Rows of the memory section split into reads and writes (the view shows them as two lists). */
export function memoryByOp(memory) {
  return { reads: (memory || []).filter((m) => m.op === 'read'), writes: (memory || []).filter((m) => m.op === 'write') };
}

/** Planner capability ids grouped by family ({family, ids}) for a compact "what it was shown" line. */
export function offeredFamilies(ids) {
  const by = new Map();
  for (const id of ids || []) { const f = String(id).split('.')[0]; if (!by.has(f)) by.set(f, []); by.get(f).push(String(id)); }
  return [...by].map(([family, list]) => ({ family, ids: list })).sort((x, y) => x.family.localeCompare(y.family));
}
