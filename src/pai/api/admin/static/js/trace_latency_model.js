// Where the time of one request went (Traces overview, "Latency"; PAI-OBS-009). Pure logic, no DOM. The wait, from the
// request's start to its answer, is cut into three parts that follow each other and add up to the whole:
//   before   until the model that writes the plan is called (devices, memory, choosing the tools, building the prompt)
//   planning until the plan is checked and ready (corrections included)
//   execution until the answer (tools, approvals, checks, the reply; a later stage or a replan is inside it)
// Each part lists its steps with the time they started and took. Work done after the answer is listed apart.
import { buildFlatTree, llmTiming } from './trace_tree.js';

export const PHASE = Object.freeze({ BEFORE: 'before', PLANNING: 'planning', EXECUTION: 'execution' });
const PHASE_LABEL = { before: 'Before planning', planning: 'Planning', execution: 'Execution' };
/** Steps shorter than this are summed up in one line instead of drawn. */
export const MIN_STEP_MS = 5;

const MODEL_LABEL = {
  planner: 'Model writes the plan', planner_correction: 'Model corrects the plan', planner_next_stage: 'Model plans the next stage',
  planner_recovery: 'Model repairs the plan', planner_explore: 'Model picks what to look at',
  planner_step_repair: 'Model corrects a failed step',
  planner_outline: 'Model writes the outline', planner_expand: 'Model details one step',
  planner_script: 'Model writes the plan as a script',
  planner_capability_select: 'Model picks the tools', chat_router: 'Model decides: chat or action',
};
const MODEL_LABEL_UNDER = { 'orchestrator.chat_reply': 'Model writes the reply', 'orchestrator.outcome_check': 'Model checks the result' };
const EXECUTOR = /^executor\.[a-z_]+\.execute_task$/;
const ROUTER_CALL = /^router\.(generate|stream)_request$/;
const BACKGROUND = 'orchestrator.store_interaction';

// label; `open`: its own steps are listed under it. A span with no entry is looked through: its children count instead.
const STEPS = {
  'orchestrator.device_snapshot': { label: 'Reading your devices' },
  'device_manager.list_devices': { label: 'Reading your devices' },
  'orchestrator.route': { label: 'Deciding: chat or action', open: true },
  'router.describe_with_schema': { label: 'Listing the available tools' },
  'memory.recall': { label: 'Recalling memory' },
  'skills.guides': { label: 'Looking for guides' },
  'capability_selector.select': { label: 'Choosing the tools', open: true },
  'capability_selector.rag': { label: 'Search by meaning (RAG)' },
  'capability_selector.pick': { label: 'Pick single tools' },
  'capability_selector.keywords': { label: 'Keyword search' },
  'capability_selector.families': { label: 'Model picks the tool families', model: true },
  'planner.verify': { label: 'Checking the plan' },
  'state.snapshot': { label: 'Saving the state' },
  'orchestrator.stage': { label: 'Next stage', open: true },
  'orchestrator.explore': { label: 'Looking around after a failure', open: true },
  'dag.step_repair': { label: 'Correcting a failed step', open: true },
  'orchestrator.replan': { label: 'Replanning after a failure', open: true },
  'orchestrator.outcome_check': { label: 'Checking the result', open: true },
  'orchestrator.chat_reply': { label: 'Writing the reply', open: true },
  'task_runner.select_device': { label: 'Choosing the device' },
  'action.select_device': { label: 'Choosing the device' },
  'task_runner.authorize': { label: 'Checking permission' },
  'action.authorize': { label: 'Checking permission' },
  'authz.authorize': { label: 'Checking permission' },
  'task.create': { label: 'Creating the task' },
  'task.confirm': { label: 'Waiting for your approval', wait: true },
};

const ended = (n) => (n.rawEvents || []).some((e) => e.kind === 'span.end' || e.kind === 'trace.end');
const endOf = (n, now) => (ended(n) || !n.rawEvents?.length ? Math.max(n.endTs ?? n.startTs, n.startTs + (n.duration_ms || 0) / 1000) : now);
const isPlannerRoute = (route) => typeof route === 'string' && route.startsWith('planner') && route !== 'planner_capability_select';

function stepOf(node, parents) {
  if (node.name.startsWith('dag.task:')) return { label: `Tool: ${node.name.slice(9)}`, open: true };
  if (EXECUTOR.test(node.name)) return { label: 'Running it' };
  if (node.name.startsWith('capability_selector.tools:')) return { label: `Model picks from ${node.name.slice(26)}`, model: true };
  if (ROUTER_CALL.test(node.name)) {
    const under = parents.map((p) => MODEL_LABEL_UNDER[p.name]).find(Boolean);
    const route = node.attributes?.route;
    return { label: under || MODEL_LABEL[route] || (route ? `Model call (${route})` : 'Model call'), model: true };
  }
  return Object.hasOwn(STEPS, node.name) ? STEPS[node.name] : null;
}

/** First-token and reasoning time of the one model call of `node`; null when there is none or several. A streamed call is
 *  recorded next to its router span (under the same `parent`), any other call inside it. */
function modelTiming(node, parent) {
  const calls = [];
  const walk = (n) => { if (n.kind === 'llm') calls.push(n); n.children.forEach(walk); };
  walk(node);
  if (!calls.length) calls.push(...(parent?.children || []).filter((n) => n.kind === 'llm' && n.startTs < endOf(node, Infinity) && endOf(n, Infinity) > node.startTs));
  if (calls.length !== 1) return null;
  const res = calls[0].attributes?.response || {};
  const t = llmTiming(res);
  return {
    firstTokenMs: t.ttftMs, reasoningMs: t.reasoningMs, reasoningTokens: t.reasoningTokens, reasoningEstimated: t.reasoningEstimated,
    promptTokens: res.prompt_tokens ?? null, completionTokens: res.completion_tokens ?? null,
  };
}

/** Total length (s) covered by the intervals, overlaps (tasks side by side) counted once. */
export function covered(intervals) {
  let sum = 0, until = -Infinity;
  for (const [a, b] of [...intervals].sort((x, y) => x[0] - y[0])) { if (b > until) { sum += b - Math.max(a, until); until = b; } }
  return sum;
}

/** The steps of the part [from, to] (seconds), in the order they started. */
function stepsIn(root, from, to, now) {
  const rows = [];
  const add = (node, depth, start, end, extra) => {
    const a = Math.max(start, from), b = Math.min(end, to);
    if ((b - a) * 1000 >= MIN_STEP_MS) rows.push({ nodeId: node.id, depth, startMs: (a - from) * 1000, durationMs: (b - a) * 1000, wait: false, model: null, error: false, ...extra });
  };
  const walk = (node, depth, parents) => {
    const start = node.startTs, end = endOf(node, now);
    if (end <= from || start >= to || node.name === BACKGROUND) return;
    const step = node === root ? null : stepOf(node, parents);
    const children = [...node.children].sort((x, y) => x.startTs - y.startTs);
    if (step) add(node, depth, start, end, { label: step.label, wait: !!step.wait, model: step.model ? modelTiming(node, parents[0]) : null, error: !!node.error });
    else if (!children.length && node !== root && node.kind !== 'llm' && node.kind !== 'tool') add(node, depth, start, end, { label: node.name, error: !!node.error });
    // Traces from before the RAG and keyword steps had spans of their own: the time ahead of the model's turn.
    if (node.name === 'capability_selector.select' && !children.some((c) => /\.(rag|keywords)$/.test(c.name))) {
      const how = node.attributes?.rag_reason ? 'Search by meaning (RAG)' : null;
      if (how && children.length) add(node, depth + 1, start, children[0].startTs, { label: how });
    }
    if (step && !step.open) return;
    children.forEach((c) => walk(c, step ? depth + 1 : depth, [node, ...parents]));
    if (node.name === 'decomposer.decompose') {
      const call = children.find((c) => ROUTER_CALL.test(c.name));
      if (call) {
        const before = children.filter((c) => c.startTs < call.startTs).map((c) => endOf(c, now));
        add(node, depth, Math.min(call.startTs, Math.max(start, ...before)), call.startTs, { label: 'Building the prompt' });
      }
    }
  };
  walk(root, 0, []);
  return order(rows);
}

/** Steps by start time, each followed by its own steps. */
function order(rows) {
  const groups = [];
  for (const r of rows) { if (r.depth === 0 || !groups.length) groups.push([r]); else groups[groups.length - 1].push(r); }
  return groups.sort((x, y) => x[0].startMs - y[0].startMs).flat();
}

/**
 * The latency view of one chat request, or null for any other trace (an agent run, one direct action).
 * Returns { totalMs, running, phases: [{id, label, durationMs, share, steps, otherMs}], after: [{label, durationMs, nodeId}] }.
 */
export function buildLatency(events) {
  const nodes = buildFlatTree(events || []).map((e) => e.node);
  const root = nodes.find((n) => n.kind === 'trace.start' && n.name === 'orchestrator.run');
  if (!root) return null;
  const now = Math.max(...nodes.map((n) => Math.max(n.endTs ?? 0, n.startTs)));
  const start = root.startTs, end = endOf(root, now);
  if (!(end > start)) return null;
  const planner = nodes.find((n) => n.name === 'orchestrator.planner');
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const inPlanner = (n) => { for (let p = n; p; p = byId.get(p.parentId)) if (p === planner) return true; return false; };
  const clamp = (t) => Math.min(end, Math.max(start, t));
  const calls = planner ? nodes.filter((n) => ROUTER_CALL.test(n.name) && inPlanner(n)
    && (isPlannerRoute(n.attributes?.route) || byId.get(n.parentId)?.name === 'decomposer.decompose')) : [];
  const planned = planner ? clamp(endOf(planner, now)) : start;
  const asked = calls.length ? clamp(Math.min(...calls.map((c) => c.startTs))) : planned;
  const cuts = [[PHASE.BEFORE, start, asked], [PHASE.PLANNING, asked, planned], [PHASE.EXECUTION, planned, end]];
  const phases = cuts.map(([id, from, to]) => {
    const steps = to > from ? stepsIn(root, from, to, now) : [];
    const known = covered(steps.filter((s) => s.depth === 0).map((s) => [s.startMs, s.startMs + s.durationMs]));
    const durationMs = (to - from) * 1000;
    return { id, label: PHASE_LABEL[id], durationMs, share: (to - from) / (end - start), steps, otherMs: Math.max(0, durationMs - known) };
  });
  const after = nodes.filter((n) => n.name === BACKGROUND).map((n) => ({ label: 'Saving to memory', durationMs: (endOf(n, now) - n.startTs) * 1000, nodeId: n.id }))
    .filter((x) => x.durationMs >= MIN_STEP_MS);
  return { totalMs: (end - start) * 1000, running: !ended(root), phases, after };
}
