// Pure logic (no DOM) for the Traces detail pane: the few attributes of a span worth reading at a glance, as
// [label, value, tone] rows (tone: '' | 'warn' | 'good'). The full attribute dump stays below them, nothing is hidden.
import { fmtTokens, fmtMs } from './format.js';

const num = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null);
const pct = (v) => (num(v) == null ? '' : ` (${v}%)`);

/** Capability retrieval (what the planner was shown): set on `decomposer.decompose` when orchestration.capability_retrieval is on. */
export function retrievalRows(a = {}) {
  if (a.retrieval == null && a.retrieval_by == null) return searchRows(a);
  const rows = [['Capability retrieval', String(a.retrieval ?? '—') + (a.retrieval_by && a.retrieval_by !== 'none' ? ` · decided by ${a.retrieval_by}` : '')]];
  if (num(a.retrieval_shown) != null && num(a.retrieval_of) != null) rows.push(['Capabilities shown', `${a.retrieval_shown} of ${a.retrieval_of}`]);
  if (num(a.retrieval_tokens_full) != null) {
    const saved = num(a.retrieval_tokens_saved) || 0;
    rows.push(['Capability tokens', `${fmtTokens(a.retrieval_tokens_shown)} shown of ${fmtTokens(a.retrieval_tokens_full)} (estimated)`]);
    rows.push(['Tokens saved', `${fmtTokens(saved)}${pct(a.retrieval_saved_pct)}`, saved > 0 ? 'good' : '']);
  }
  const groups = shownGroups(a);
  if (groups.length) rows.push(['Families shown', groups.map((g) => `${g.family} (${g.ids.length})`).join(', ')]);
  if (Array.isArray(a.retrieval_hidden_families) && a.retrieval_hidden_families.length) rows.push(['Families left out', a.retrieval_hidden_families.join(', ')]);
  if (num(a.retrieval_select_ms) != null) rows.push(['Selection time', fmtMs(a.retrieval_select_ms)]);
  return [...rows, ...searchRows(a)];
}

/** A search of the tools that were not shown (PAI-ORCH-041): who asked, and what it found among how many. */
function searchRows(a) {
  if (!Array.isArray(a.tool_search_found)) return [];
  const found = a.tool_search_found.length ? a.tool_search_found.join(', ') : 'nothing';
  return [['Found by search', `${found} (asked by ${a.tool_search_by ?? '—'}, ${a.tool_search_of ?? '?'} hidden)`]];
}

/** The capabilities the planner was offered (`retrieval_shown_ids`), grouped by family: [{family, ids}]. */
export function shownGroups(a = {}) {
  const ids = Array.isArray(a.retrieval_shown_ids) ? a.retrieval_shown_ids.map(String) : [];
  const by = new Map();
  for (const id of ids) { const f = id.split('.')[0]; if (!by.has(f)) by.set(f, []); by.get(f).push(id); }
  return [...by].map(([family, list]) => ({ family, ids: list })).sort((x, y) => x.family.localeCompare(y.family));
}

/** Guard findings on a span (PromptGuard): only what is NOT clean, so a normal span adds no row. */
export function guardRows(a = {}) {
  const rows = [];
  if (a['guard.request.safe'] === false) {
    const tags = Array.isArray(a['guard.request.injection_tags']) ? a['guard.request.injection_tags'].join(', ') : '';
    rows.push(['Guard (request)', `flagged${tags ? `: ${tags}` : ''}`, 'warn']);
  }
  if (num(a['guard.request.boundary_escapes'])) rows.push(['Guard (request)', `${a['guard.request.boundary_escapes']} boundary token(s) escaped`, 'warn']);
  if (a['guard.response.jailbreak_success']) rows.push(['Guard (response)', 'jailbreak detected', 'warn']);
  if (num(a['guard.response.secrets_redacted'])) rows.push(['Guard (response)', `${a['guard.response.secrets_redacted']} secret(s) redacted`, 'warn']);
  if (num(a['guard.response.tool_calls_stripped'])) rows.push(['Guard (response)', `${a['guard.response.tool_calls_stripped']} tool call(s) stripped`, 'warn']);
  if (a['guard.response.fallback_used']) rows.push(['Guard (response)', 'fallback reply used', 'warn']);
  return rows;
}

/** Prompt identity and size for spans that render a prompt template. */
export function promptRows(a = {}) {
  const rows = [];
  if (a['prompt.id']) rows.push(['Prompt', `${a['prompt.id']} ${a['prompt.version'] || ''}`.trim() + (a['prompt.sha256'] ? ` · ${String(a['prompt.sha256']).slice(0, 8)}` : '')]);
  const est = a.prompt_tokens_estimate;
  if (est && typeof est === 'object') {
    const total = Object.values(est).reduce((s, v) => s + (num(v) || 0), 0);
    if (total) rows.push(['Prompt tokens (estimated)', `${fmtTokens(total)} · ${Object.entries(est).filter(([, v]) => num(v)).sort((x, y) => y[1] - x[1]).map(([k, v]) => `${k} ${fmtTokens(v)}`).join(', ')}`]);
  }
  return rows;
}

const kb = (n) => (n >= 1024 ? `${(n / 1024).toFixed(1)} KB` : `${n} B`);

/** Large values this span writes that another span of the same trace already holds (`trace_warnings`, set by the tracer). */
export function repeatRows(a = {}) {
  const warnings = Array.isArray(a.trace_warnings) ? a.trace_warnings.filter((w) => w && w.code === 'repeated_value') : [];
  return warnings.map((w) => ['Repeated data', `${w.key} (${kb(num(w.bytes) || 0)}) is also in ${w.first_seen_in?.span || 'another span'}`, 'warn']);
}

/** Whole-trace total from the root `trace.end`: how much of the trace is the same value written again. */
export function repeatSummary(events) {
  const end = (events || []).find((ev) => ev.kind === 'trace.end');
  const a = end?.attributes || {};
  return num(a.repeated_value_count) ? { count: a.repeated_value_count, bytes: num(a.repeated_bytes) || 0 } : null;
}

/** Per-span-name extras that were only visible inside the raw attribute dump. */
function extraRows(name, a) {
  const rows = [];
  if (name === 'orchestrator.chat_reply') {
    if (num(a.prior_result_count) != null) rows.push(['Step results given to the reply', String(a.prior_result_count)]);
    if (num(a.first_token_ms_since_request) != null) rows.push(['First token after request', fmtMs(a.first_token_ms_since_request)]);
  } else if (name === 'router.build_index') {
    const offline = Array.isArray(a.offline_devices) ? a.offline_devices.length : null;
    if (offline) rows.push(['Offline devices', String(offline), 'warn']);
    const missing = Array.isArray(a.missing_from_catalog) ? a.missing_from_catalog.length : (a.missing_from_catalog && typeof a.missing_from_catalog === 'object' ? Object.keys(a.missing_from_catalog).length : 0);
    if (missing) rows.push(['Missing from catalog', String(missing), 'warn']);
  } else if (name === 'memory.recall' && a.counts && typeof a.counts === 'object') {
    rows.push(['Recalled', Object.entries(a.counts).map(([k, v]) => `${k} ${v}`).join(', ')]);
  } else if (name === 'decomposer.decompose') {
    if (num(a.llm_ms) != null) rows.push(['Planner model time', fmtMs(a.llm_ms)]);
    if (num(a.task_count) != null) rows.push(['Tasks planned', String(a.task_count)]);
  }
  return rows;
}

/** All highlight rows for one span node ({name, attributes}). */
export function highlightRows(node) {
  const a = node?.attributes || {};
  return [...retrievalRows(a), ...promptRows(a), ...guardRows(a), ...repeatRows(a), ...extraRows(node?.name, a)];
}

/** Whole-trace roll-up of retrieval for the stats bar: null when retrieval never ran. */
export function retrievalSummary(events) {
  let ran = 0, saved = 0, full = 0, replans = 0, by = null;
  for (const ev of events || []) {
    if (ev.kind !== 'span.end' || ev.name !== 'decomposer.decompose') continue;
    const a = ev.attributes || {};
    if (num(a.retrieval_tokens_full) == null) continue;
    ran++; saved += num(a.retrieval_tokens_saved) || 0; full += a.retrieval_tokens_full;
    if (a.retrieval === 'full_replan' || a.retrieval === 'retry') replans++; else by = a.retrieval_by || by;
  }
  return ran ? { saved, full, pct: full ? Math.round((1000 * saved) / full) / 10 : 0, replans, by } : null;
}
