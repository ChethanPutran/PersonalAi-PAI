// Traces "Overview": renders buildOverview() (trace_overview_model.js) as one readable page: route and planner, the plan's
// tasks, every tool call with its input and output (and, for a built-in on a provider chain, which providers were tried),
// every model call, and memory reads/writes. Rows open their span in
// the tree (`onOpen(traceId, nodeId)`); a linked trace opens with `onOpenTrace(traceId)`. Long values start collapsed with
// their size; JSON is pretty-printed with pretty.js. Not a route of its own: traces.js mounts it.
import { h } from '../dom.js';
import { statusChip, btn } from '../ui.js';
import { jsonTree, prettyText } from '../pretty.js';
import { fmtMs, fmtCost, fmtTokens } from '../format.js';
import { STATUS_CHIP, PROVIDER_STEP, valueSize, isLongValue, memoryByOp, offeredFamilies } from '../trace_overview_model.js';
import { isQuiet } from '../look.js';
import { latencySection } from './trace_latency.js';
import { selectionBlock } from './tool_selection.js';
import { reasoningText } from '../trace_tree.js';
import { shortValue, taskToolRows, taskToolHeadline } from '../quiet_views_model.js';

const STATUS_LABEL = { awaiting_confirmation: 'awaiting approval' };
const chip = (status) => statusChip(STATUS_CHIP[status] || 'neutral', STATUS_LABEL[status] || status);
const kb = (chars) => (chars >= 1024 ? `${(chars / 1024).toFixed(1)} KB` : `${chars} chars`);
const shortId = (id) => (id && id.length > 12 ? `${id.slice(0, 8)}…` : id || '—');
const dash = (v) => (v == null || v === '' ? '—' : v);

/** A value (any JSON or text) as a pretty tree; long ones collapsed behind a summary that says how big they are. */
export function valueBlock(title, value, { cls = '', open = null } = {}) {
  if (value == null || (typeof value === 'object' && !Array.isArray(value) && !Object.keys(value).length)) {
    return h('div', { class: 'ov-value ov-empty' }, h('span', { class: 'ov-value-title' }, title), h('span', { class: 'faint' }, ' none recorded'));
  }
  const long = open == null ? isLongValue(value) : !open;
  const body = () => h('div', { class: `code jt-wrap ov-code ${cls}` }, typeof value === 'string' && prettyText(value) === value ? h('pre', { class: 'jt-str jt-multi' }, value) : jsonTree(value));
  const details = h('details', { class: 'ov-value' }, h('summary', {}, h('span', { class: 'ov-value-title' }, title), h('span', { class: 'faint' }, ` · ${kb(valueSize(value))}`)));
  // Built when first opened: a trace can hold dozens of large prompts.
  let built = false;
  details.addEventListener('toggle', () => { if (details.open && !built) { built = true; details.append(body()); } });
  if (!long) { details.open = true; built = true; details.append(body()); }
  return details;
}

/** A clickable row/card: Enter or Space opens it too. */
function clickable(el, open) {
  if (!open) return el;
  el.classList.add('clickable'); el.tabIndex = 0;
  el.addEventListener('click', (e) => { if (e.target.closest('details, summary, button, a')) return; open(); });
  el.addEventListener('keydown', (e) => { if ((e.key === 'Enter' || e.key === ' ') && e.target === el) { e.preventDefault(); open(); } });
  return el;
}

const section = (id, title, count, ...body) => h('section', { class: 'ov-section', id, 'aria-label': title },
  h('div', { class: 'section-title' }, title, count == null ? '' : ` (${count})`), ...body);
const empty = (text) => h('div', { class: 'faint ov-none' }, text);

function totalsStrip(t, links, onOpenTrace) {
  const c = (cls, label, value) => h('span', { class: `stat-chip ${cls}` }, label, ' ', h('b', {}, value));
  return h('div', { class: 'ov-totals' },
    c('tool', 'Tool calls', `${t.tools}${t.toolsFailed ? ` · ${t.toolsFailed} not ok` : ''}${t.toolsWaiting ? ` · ${t.toolsWaiting} waiting` : ''}`),
    c('llm', 'LLM calls', `${t.llmCalls} · ${fmtTokens(t.tokens)} tok${t.llmMs ? ` · ${fmtMs(t.llmMs)}` : ''}`),
    c('cost', 'Cost', `${fmtCost(t.costUsd)}${t.unpricedCalls ? ` (+${t.unpricedCalls} unpriced)` : ''}`),
    c('', 'Memory', `${t.memoryReads} recall · ${t.memoryWrites} write${t.quarantined ? ` · ${t.quarantined} quarantined` : ''}`),
    c('', 'Tasks', `${t.tasks}${t.stages ? ` · ${t.stages} stage` : ''}${t.replans ? ` · ${t.replans} replan` : ''}`),
    t.providerChains ? c(t.providerUnanswered ? 'warn' : '', 'Providers', `${t.providerChains} chain${t.providerChains === 1 ? '' : 's'}${t.providerFailures ? ` · ${t.providerFailures} failed over` : ''}${t.providerSkips ? ` · ${t.providerSkips} skipped` : ''}${t.providerUnanswered ? ` · ${t.providerUnanswered} unanswered` : ''}`) : null,
    links.length ? h('span', { class: 'ov-links' }, 'Linked traces: ', links.map((l) => {
      const b = btn(l.label, { size: 'sm', variant: 'ghost', ic: 'chevron', title: `${l.relation.replace(/_/g, ' ')}${l.followUp ? ` (${l.followUp})` : ''} · ${l.traceId}${l.status ? ` · ${l.status}` : ''}` });
      b.addEventListener('click', () => onOpenTrace(l.traceId));
      return b;
    })) : null);
}

function routeSection(ov, onOpen) {
  const r = ov.route;
  const rows = [];
  if (r) {
    rows.push(clickable(h('div', { class: 'ov-kv' }, h('b', {}, 'Route '), r.route ? h('code', {}, r.route) : '—', r.how ? h('span', { class: 'faint' }, ` decided by ${r.how}`) : null,
      r.fastChatPath ? h('span', { class: 'hl-good' }, ' · fast chat path (no planner call)') : null,
      r.strategy ? [h('b', { class: 'ov-gap' }, 'Strategy '), h('code', {}, r.strategy)] : null, r.strategyChosenBy ? h('span', { class: 'faint' }, ` (${r.strategyChosenBy}${r.strategyReason ? `: ${r.strategyReason}` : ''})`) : null,
      r.hierarchicalFallback ? h('span', { class: 'hl-warn' }, ` · outline fallback: ${r.hierarchicalFallback}`) : null,
      r.superseded ? h('span', { class: 'hl-warn' }, ' · superseded by a newer message') : null), () => onOpen(ov.route.traceId, r.nodeId)));
  }
  for (const p of ov.planner) {
    const fams = offeredFamilies(p.offered);
    rows.push(clickable(h('div', { class: 'ov-planner' },
      h('div', { class: 'ov-kv' }, h('b', {}, `Planner · ${p.scope}${p.isRetry ? ' (retry)' : ''}${p.via ? ` · ${p.via}` : ''} `),
        p.promptId ? h('code', {}, `${p.promptId} ${p.promptVersion || ''}`.trim()) : h('span', { class: 'faint' }, 'prompt not recorded'),
        h('span', { class: 'faint' }, ` · ${p.taskCount ?? '?'} task(s)${p.llmMs != null ? ` · model ${fmtMs(p.llmMs)}` : ''}${p.valid === false ? ' · plan INVALID' : ''}`),
        p.error ? h('span', { class: 'err-text' }, ` ${p.error}`) : null),
      h('div', { class: 'ov-kv' }, h('b', {}, 'Shown '), `${p.offeredCount}${p.ofCount && p.ofCount !== p.offeredCount ? ` of ${p.ofCount}` : ''} capabilities`,
        h('span', { class: 'faint' }, p.offeredFrom === 'retrieval' ? ` (retrieval: ${p.retrieval || '?'}${p.retrievalBy ? ` by ${p.retrievalBy}` : ''})` : ' (all available)'),
        p.hiddenFamilies.length ? [h('b', { class: 'ov-gap' }, 'Left out '), h('span', { class: 'mono' }, p.hiddenFamilies.join(', '))] : null),
      selectionBlock(p.selection),
      fams.length ? h('details', { class: 'ov-value' }, h('summary', {}, h('span', { class: 'ov-value-title' }, 'Capabilities shown'), h('span', { class: 'faint' }, ` · ${p.offeredCount}`)),
        h('div', { class: 'ov-families' }, fams.map((g) => h('div', {}, h('b', {}, g.family), ' ', h('span', { class: 'mono faint' }, g.ids.map((id) => id.slice(g.family.length + 1)).join(', ')))))) : null,
      valueBlock('Plan produced', p.plan, { open: false }),
      p.response != null ? valueBlock('Planner response (raw)', p.response, { open: false }) : null), () => onOpen(p.traceId, p.nodeId)));
  }
  return section('ov-route', 'Route and planner', null, rows.length ? rows : empty('No route decision or planner call in this trace (slash command, direct action or an older trace).'));
}

function tasksSection(ov, onOpen) {
  if (!ov.tasks.length) return section('ov-tasks', 'Tasks', 0, empty('No plan recorded.'));
  return section('ov-tasks', 'Tasks', ov.totals.tasks, ov.tasks.map((g) => h('div', { class: 'ov-group' },
    clickable(h('div', { class: 'ov-group-head' }, h('b', {}, g.label), g.planId ? h('code', {}, ` ${g.planId}`) : null, g.via ? h('span', { class: 'faint' }, ` · ${g.via}`) : null,
      g.failedSteps.length ? h('span', { class: 'faint' }, ` · replaces ${g.failedSteps.join(', ')}`) : null, g.outcome ? h('span', { class: 'hl-warn' }, ` · ${g.outcome}`) : null,
      g.error ? h('span', { class: 'err-text' }, ` ${g.error}`) : null,
      g.verificationIssues.length ? h('span', { class: 'hl-warn' }, ` · ${g.verificationIssues.length} verification issue(s)`) : null), (g.planNodeId || g.scopeNodeId) ? () => onOpen(g.traceId, g.scopeNodeId || g.planNodeId) : null),
    h('table', { class: 'data ov-table' },
      h('thead', {}, h('tr', {}, ['#', 'Step', 'Capability', 'Depends on', 'Status', 'Time', 'Error'].map((x) => h('th', {}, x)))),
      h('tbody', {}, g.tasks.map((t, i) => clickable(h('tr', { title: t.plannedId && t.plannedId !== t.id ? `planned as ${t.plannedId}` : '' },
        h('td', { class: 'num faint' }, String(i + 1)), h('td', {}, h('code', {}, t.id), t.tainted ? h('span', { class: 'hl-warn', title: 'reads untrusted data: asks again' }, ' tainted') : null),
        h('td', { class: 'mono' }, t.capability), h('td', { class: 'mono faint' }, t.dependsOn.length ? t.dependsOn.join(', ') : '—'),
        h('td', {}, chip(t.status)), h('td', { class: 'num' }, t.durationMs == null ? '—' : fmtMs(t.durationMs)),
        h('td', { class: 'err-text', title: t.error || '' }, t.error || '')), t.nodeId ? () => onOpen(t.traceId, t.nodeId) : null)))))));
}

const STEP_CLASS = { [PROVIDER_STEP.ANSWERED]: 'hl-good', [PROVIDER_STEP.STOPPED]: 'hl-warn', [PROVIDER_STEP.FAILED]: 'err-text', [PROVIDER_STEP.SKIPPED]: 'faint', [PROVIDER_STEP.NOT_TRIED]: 'faint' };

/** One provider of a chain: its name, what happened, and why (failure kind and message, or readiness state and detail). */
function providerStep(step) {
  const why = step.result === PROVIDER_STEP.FAILED ? [step.failure, step.message].filter(Boolean).join(': ')
    : step.result === PROVIDER_STEP.SKIPPED ? [step.state ? step.state.replace(/_/g, ' ') : null, step.detail].filter(Boolean).join(': ')
      : step.result === PROVIDER_STEP.STOPPED ? `answered with ${step.failure || 'an error'} (no failover)` : '';
  return h('li', { class: 'ov-provider-step' }, h('code', {}, step.provider), ' ', h('span', { class: STEP_CLASS[step.result] || '' }, step.result),
    why ? h('span', { class: 'faint' }, ` · ${why}`) : null);
}

/** A `provider.chain` span (provider auto mode): which providers were tried, skipped, failed and which answered. */
function providerChainBlock(c, onOpen, { withTool = false } = {}) {
  const head = h('div', { class: 'ov-kv' }, h('b', {}, 'Providers '), h('code', {}, `${dash(c.family)}.${dash(c.operation)}`),
    c.pinned ? h('span', { class: 'faint' }, ' · pinned to one provider') : null,
    withTool && c.tool ? h('span', { class: 'faint' }, ` · in ${c.tool}`) : null,
    h('span', { class: c.outcome === 'answered' ? 'hl-good' : 'hl-warn' }, ` · ${c.answeredBy ? `${c.outcome} by ${c.answeredBy}` : c.outcome}`),
    c.totalMs != null ? h('span', { class: 'faint' }, ` · ${fmtMs(c.totalMs)}`) : null,
    c.error ? h('span', { class: 'err-text' }, ` ${c.error}`) : null);
  const el = h('div', { class: 'ov-providers' }, head, c.steps.length ? h('ol', { class: 'ov-provider-steps' }, c.steps.map(providerStep)) : null);
  // Inside a tool card the card opens its own span; this opens the chain's span instead.
  el.addEventListener('click', (e) => { e.stopPropagation(); onOpen(c.traceId, c.nodeId); });
  el.classList.add('clickable');
  return el;
}

function toolsSection(ov, onOpen) {
  const loose = (ov.providers || []).filter((c) => !c.tool);
  const looseBlock = loose.length ? h('div', { class: 'ov-io' }, h('div', { class: 'faint' }, `Provider chains outside a tool call (${loose.length})`),
    loose.map((c) => providerChainBlock(c, onOpen))) : null;
  if (!ov.tools.length) return section('ov-tools', 'Tool calls', 0, empty('No tool was called.'), looseBlock);
  return section('ov-tools', 'Tool calls', ov.tools.length, looseBlock, ov.tools.map((t) => clickable(h('div', { class: `ov-call ov-${STATUS_CHIP[t.status] || 'neutral'}` },
    h('div', { class: 'ov-call-head' }, chip(t.status), h('b', { class: 'mono' }, t.capability), t.taskId ? h('code', { class: 'faint' }, t.taskId) : null,
      h('span', { class: 'faint' }, `plugin ${dash(t.plugin)} · device `), h('code', { title: t.deviceId || '' }, shortId(t.deviceId)),
      t.executorId ? h('span', { class: 'faint' }, ` · executor ${t.executorId}`) : null, t.attempts > 1 ? h('span', { class: 'hl-warn' }, ` · ${t.attempts} attempts`) : null,
      h('span', { class: 'faint ov-right' }, [t.via || (t.scope !== 'initial' ? t.scope : ''), t.durationMs == null ? '' : fmtMs(t.durationMs)].filter(Boolean).join(' · '))),
    t.authorization && t.authorization.effect && String(t.authorization.effect).toLowerCase() !== 'allow' ? h('div', { class: 'hl-warn' }, `Authorization: ${t.authorization.effect}${t.authorization.reason ? ` (${t.authorization.reason})` : ''}`) : null,
    t.confirmation ? h('div', { class: 'faint' }, `Approval: ${t.confirmation.outcome || '?'}${t.confirmation.reason ? ` · ${t.confirmation.reason}` : ''}${t.confirmation.waitMs != null ? ` · waited ${fmtMs(t.confirmation.waitMs)}` : ''}`) : null,
    h('div', { class: 'ov-io' }, valueBlock('Input', t.input),
      t.error ? valueBlock('Error', t.error, { cls: 'err', open: true }) : null,
      t.error && t.output == null ? null : valueBlock('Output', t.output)),
    t.outputDescriptor && t.output == null ? h('div', { class: 'faint' }, `Output not stored (${t.outputDescriptor.kind || 'value'}, ${t.outputDescriptor.size ?? '?'} bytes)`) : null,
    (t.providers || []).map((c) => providerChainBlock(c, onOpen))),
  () => onOpen(t.traceId, t.nodeId))));
}

function llmSection(ov, onOpen) {
  if (!ov.llm.length) return section('ov-llm', 'LLM calls', 0, empty('No model was called.'));
  return section('ov-llm', 'LLM calls', ov.llm.length, ov.llm.map((c) => clickable(h('div', { class: 'ov-call' },
    h('div', { class: 'ov-call-head' }, c.error ? chip('failed') : null, h('b', {}, c.purpose || 'model call'), c.route ? h('span', { class: 'faint' }, ` route ${c.route}`) : null,
      h('code', {}, `${dash(c.provider)}/${dash(c.model)}`),
      h('span', { class: 'mono' }, `${fmtTokens(c.promptTokens)} in · ${fmtTokens(c.completionTokens)} out`), h('span', { class: 'mono' }, c.costUsd == null ? 'cost —' : fmtCost(c.costUsd)),
      h('span', { class: 'faint' }, [c.durationMs == null ? null : fmtMs(c.durationMs), c.ttftMs == null ? null : `first token ${fmtMs(c.ttftMs)}`, reasoningText(c, fmtMs),
        c.avgTokenMs == null ? null : `${c.avgTokenMs} ms between tokens`, c.tokensPerSecond == null ? null : `${c.tokensPerSecond} tokens/s`, c.finishReason ? `finish ${c.finishReason}` : null,
        c.retries ? `${c.retries} retr${c.retries === 1 ? 'y' : 'ies'}` : null].filter(Boolean).join(' · ')),
      h('span', { class: 'faint ov-right' }, [c.via, c.scope !== 'initial' ? c.scope : null].filter(Boolean).join(' · '))),
    c.error ? h('div', { class: 'err-text' }, c.error) : null,
    h('div', { class: 'ov-io' }, valueBlock('Prompt', c.prompt, { cls: 'prompt', open: false }), valueBlock('Response', c.response, { cls: 'response', open: false }))),
  () => onOpen(c.traceId, c.nodeId))));
}

function memoryTable(rows, onOpen, kind) {
  if (!rows.length) return empty(kind === 'read' ? 'No memory was read.' : 'Nothing was written to memory.');
  return h('table', { class: 'data ov-table' },
    h('thead', {}, h('tr', {}, ['Operation', 'Store', kind === 'read' ? 'Found' : 'Written', 'Detail', 'Time', ''].map((x) => h('th', {}, x)))),
    h('tbody', {}, rows.map((m) => clickable(h('tr', {},
      h('td', { class: `mono${m.nested ? ' ov-nested' : ''}` }, m.name), h('td', {}, m.store),
      h('td', { class: 'num' }, m.count == null ? '—' : String(m.count)),
      h('td', { class: 'faint' }, [m.detail, m.caller ? `from ${m.caller}` : null, m.wasUpdate ? 'updated' : null, m.via].filter(Boolean).join(' · ')),
      h('td', { class: 'num' }, m.durationMs == null ? '—' : fmtMs(m.durationMs)),
      h('td', {}, m.error ? h('span', { class: 'err-text', title: m.error }, m.error) : m.quarantined ? h('span', { class: 'hl-warn', title: 'MemoryGuard kept it out of memory' }, 'quarantined') : '')), () => onOpen(m.traceId, m.nodeId)))));
}

function memorySection(ov, onOpen) {
  const { reads, writes } = memoryByOp(ov.memory);
  return section('ov-memory', 'Memory', null,
    h('div', { class: 'faint' }, `Reads (${reads.length})`), memoryTable(reads, onOpen, 'read'),
    h('div', { class: 'faint' }, `Writes (${writes.length})`), memoryTable(writes, onOpen, 'write'));
}

/** Quiet look: the plan's tasks and the tool calls that ran them as ONE table (board AdminTraceDetail). A row opens its
 *  details underneath (full input, output or error, approval, the span); the HUD keeps its two sections. */
function tasksToolsSection(ov, onOpen) {
  const rows = taskToolRows(ov);
  if (!rows.length) return section('ov-tasks', 'Tasks and tool calls', null, empty('No plan recorded and no tool was called.'));
  const body = h('tbody', {});
  for (const r of rows) {
    const c = r.call;
    const detail = h('tr', { class: 'q-tt-detail', hidden: true }, h('td', { colspan: '7' }, h('div', { class: 'ov-io' },
      valueBlock('Parameters (input)', r.input, { open: true }),
      r.error ? valueBlock('Error', r.error, { cls: 'err', open: true }) : null,
      r.error && r.output == null ? null : valueBlock('Output', r.output),
      c && c.confirmation ? h('div', { class: 'faint' }, `Approval: ${c.confirmation.outcome || '?'}${c.confirmation.reason ? ` · ${c.confirmation.reason}` : ''}`) : null,
      r.nodeId ? (() => { const b = btn('Open in spans', { size: 'sm', variant: 'ghost', ic: 'chevron' }); b.addEventListener('click', () => onOpen(r.traceId, r.nodeId)); return b; })() : null)));
    const row = h('tr', { class: 'clickable', tabindex: '0', 'aria-expanded': 'false' },
      h('td', {}, r.step ? h('code', {}, r.step) : h('span', { class: 'faint' }, r.group || '—'), r.tainted ? h('span', { class: 'hl-warn', title: 'reads untrusted data: asks again' }, ' tainted') : null),
      h('td', { class: 'mono' }, r.capability),
      h('td', { class: 'faint', title: r.deviceId || '' }, shortId(r.deviceId)),
      h('td', { class: 'q-tt-val', title: shortValue(r.input, 400) }, shortValue(r.input)),
      h('td', { class: `q-tt-val${r.error ? ' q-tt-err' : ''}`, title: r.error || shortValue(r.output, 400) }, r.error ? shortValue(r.error) : shortValue(r.output)),
      h('td', {}, chip(r.status)),
      h('td', { class: 'num' }, r.durationMs == null ? '—' : fmtMs(r.durationMs)));
    const toggle = () => { detail.hidden = !detail.hidden; row.setAttribute('aria-expanded', String(!detail.hidden)); };
    row.addEventListener('click', (e) => { if (!e.target.closest('details, summary, button, a')) toggle(); });
    row.addEventListener('keydown', (e) => { if ((e.key === 'Enter' || e.key === ' ') && e.target === row) { e.preventDefault(); toggle(); } });
    body.append(row, detail);
  }
  return section('ov-tasks', 'Tasks and tool calls', null, h('div', { class: 'faint q-tt-sub' }, taskToolHeadline(ov.totals)),
    h('table', { class: 'data ov-table q-tt-table' },
      h('thead', {}, h('tr', {}, ['Step', 'Capability', 'Device', 'Input', 'Output', 'Status', 'Time'].map((x, i) => h('th', { class: i === 6 ? 'num' : '' }, x)))), body));
}

/** Fill `container` with the overview. */
export function renderOverview(container, ov, { onOpen, onOpenTrace, chainNote = null }) {
  const parts = [totalsStrip(ov.totals, ov.links, onOpenTrace), chainNote && h('div', { class: 'faint' }, chainNote),
    ov.latency && section('ov-latency', 'Latency', null, latencySection(ov.latency, ov.traceId, onOpen)),
    routeSection(ov, onOpen), ...(isQuiet() ? [tasksToolsSection(ov, onOpen)] : [tasksSection(ov, onOpen), toolsSection(ov, onOpen)]),
    llmSection(ov, onOpen), memorySection(ov, onOpen)];
  container.append(...parts.filter(Boolean));
}
