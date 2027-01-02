// Traces — LangSmith-style: filterable list, span/LLM/tool tree with waterfall bars, detail pane, live SSE,
// resizable splitters. Behaviour is a native port of the legacy page's Traces view (same endpoints and ids).
import { h, clear, preserveScroll } from '../dom.js';

// Element.append(null) would print "null" — always go through this.
const put = (el, ...nodes) => { for (const n of nodes.flat()) if (n != null && n !== false) el.append(n); return el; };
import { icon } from '../icons.js';
import { api, openTraceStream } from '../api.js';
import { btn, statusChip, errorState, copyTextButton, codeBlock } from '../ui.js';
import { jsonTree, prettyText, rawText, collectRefs, restoreFull } from '../pretty.js';
import { fmtEpoch, fmtMs, fmtCost, fmtTokens, sectionShares } from '../format.js';
import { barChart, lineChart } from '../charts.js';
import { llmCallsFromEvents, speechStepsFromEvents, callLabel, cumulative, totalsOf } from '../usage_data.js';
import { diagnosisRows } from '../diagnosis.js';
import { highlightRows, repeatSummary, retrievalSummary, shownGroups } from '../span_highlights.js';
import { buildOverview } from '../trace_overview_model.js';
import { createScriptPanel } from './trace_script.js';
import { renderOverview } from './trace_overview.js';
import { selectionBlock } from './tool_selection.js';
import { selectionSteps } from '../tool_selection_model.js';
import { isQuiet } from '../look.js';
import { fmtDayTime, filterTraces, traceSubline, stepSummary, traceHeadline, statusTile } from '../quiet_views_model.js';
import { buildFlatTree, kindFamily, visibleRows, toggleBranch, traceBounds, barGeometry, traceStats, defaultExpanded, collapseAllKeepRoots, expandAll, llmOther, llmTiming, planVsReality } from '../trace_tree.js';

const KIND_ICON = { trace: 'play', span: 'bolt', llm: 'chat', tool: 'wrench', error: 'xcircle', log: 'dot' };
// Spans with their own icon (by span name), so speech-to-text / text-to-speech stand out from generic spans.
const NAME_ICON = { 'voice.stt': 'mic', 'voice.tts': 'speaker' };
const iconFor = (node, fam) => NAME_ICON[node.name] || KIND_ICON[fam];
// Same spans also get their own colour family (k-voice / bar-voice).
const famOf = (node) => (NAME_ICON[node.name] ? 'voice' : kindFamily(node.kind === 'span.start' ? 'span.start' : node.kind));
const LS_ASIDE = 'pai_admin_traces_aside_w';
const LS_DETAIL = 'pai_admin_traces_detail_w';
const LS_VIEW = 'pai.traces.view';

function lsGet(k) { try { return parseInt(localStorage.getItem(k), 10); } catch { return NaN; } }
function lsSet(k, v) { try { localStorage.setItem(k, String(v)); } catch { /* ignore */ } }

/** Drag (mouse/touch) or arrow keys to resize `target`. invert=true: dragging right shrinks it. */
function splitter(el, target, key, { min, max, invert }) {
  const saved = lsGet(key);
  if (Number.isFinite(saved) && saved >= min) target.style.width = `${saved}px`;
  const clamp = (w) => Math.max(min, Math.min(max(), w));
  const set = (w) => { target.style.width = `${clamp(w)}px`; };
  let startX = 0; let startW = 0; let dragging = false;
  const move = (x) => { if (dragging) set(startW + (invert ? -(x - startX) : x - startX)); };
  const onMove = (e) => move(e.clientX);
  const onTouch = (e) => { move(e.touches[0].clientX); e.preventDefault(); };
  const stop = () => {
    if (!dragging) return; dragging = false; el.classList.remove('dragging'); document.body.style.cursor = ''; document.body.style.userSelect = '';
    const w = parseInt(target.style.width, 10); if (Number.isFinite(w)) lsSet(key, w);
    window.removeEventListener('mousemove', onMove); window.removeEventListener('mouseup', stop);
    window.removeEventListener('touchmove', onTouch); window.removeEventListener('touchend', stop);
  };
  const start = (x) => {
    dragging = true; startX = x; startW = target.getBoundingClientRect().width; el.classList.add('dragging');
    document.body.style.cursor = 'col-resize'; document.body.style.userSelect = 'none';
    window.addEventListener('mousemove', onMove); window.addEventListener('mouseup', stop);
    window.addEventListener('touchmove', onTouch, { passive: false }); window.addEventListener('touchend', stop);
  };
  el.addEventListener('mousedown', (e) => { e.preventDefault(); start(e.clientX); });
  el.addEventListener('touchstart', (e) => { e.preventDefault(); start(e.touches[0].clientX); }, { passive: false });
  el.addEventListener('keydown', (e) => {                 // keyboard: ← → resize by 24px (Shift: 96px)
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    e.preventDefault();
    const dir = (e.key === 'ArrowRight' ? 1 : -1) * (invert ? -1 : 1) * (e.shiftKey ? 96 : 24);
    set(target.getBoundingClientRect().width + dir); lsSet(key, parseInt(target.style.width, 10));
  });
  return () => stop();
}

export async function mount(container, ctx) {
  let alive = true; let seq = 0;
  // Quiet look (PAI-FE-011 phase 8, boards AdminTraces / AdminTraceDetail): the list is a full-width table and a trace
  // opens as its own page (breadcrumb back to the list) instead of the HUD's three resizable panes. Same data, same ids.
  const quiet = isQuiet(); let textQuery = '';
  let selectedTraceId = null; let selectedNodeId = null; let summary = null; let events = []; let flat = []; let expanded = new Set(); let treeFilter = '';
  let stream = null; let listTimer = null; let traceTimer = null; let traceAgain = false; let traces = [];

  // ---------------------------------------------------------------- DOM
  const fUser = h('input', { class: 'input', id: 'filter-user', placeholder: 'user_id', 'aria-label': 'Filter by user id', onchange: () => loadTraces() });
  const fStatus = h('select', { class: 'select', id: 'filter-status', 'aria-label': 'Filter by status', onchange: () => loadTraces() },
    [['', 'all statuses'], ['running', 'running'], ['completed', 'completed'], ['failed', 'failed']].map(([v, l]) => h('option', { value: v }, l)));
  const fErrors = h('input', { type: 'checkbox', id: 'filter-errors', onchange: () => loadTraces() });
  const fLive = h('input', { type: 'checkbox', id: 'filter-live', checked: true, onchange: () => (fLive.checked ? startStream() : stopStream()) });
  const refreshBtn = btn('', { ic: 'refresh', title: 'Refresh traces', size: 'sm', onclick: () => loadTraces() });
  refreshBtn.id = 'btn-refresh-traces';
  const list = h('div', { class: 'trace-scroll', id: 'trace-list', role: 'listbox', 'aria-label': 'Traces' });
  const head = h('div', { class: 'trace-head', id: 'trace-header' }, h('div', { class: 'faint' }, 'Select a trace on the left'));
  const stats = h('div', { class: 'trace-stats hidden', id: 'trace-stats' });
  const whyPanel = h('div', { class: 'card why-panel hidden', id: 'trace-why', role: 'region', 'aria-label': 'Why did this fail?' });
  const tSearch = h('input', { class: 'input', id: 'tree-search', placeholder: 'Search names, parameters, errors…', 'aria-label': 'Search spans by name, parameters, results or errors', oninput: (e) => { treeFilter = e.target.value; renderTree(); } });
  const expandBtn = btn('', { ic: 'chevron', title: 'Expand all', size: 'sm', onclick: () => { expanded = expandAll(flat); renderTree(); } });
  expandBtn.id = 'btn-expand-all'; expandBtn.setAttribute('aria-label', 'Expand all');
  const collapseBtn = btn('', { ic: 'minus', title: 'Collapse all', size: 'sm', onclick: () => { expanded = collapseAllKeepRoots(flat); renderTree(); } });
  collapseBtn.id = 'btn-collapse-all'; collapseBtn.setAttribute('aria-label', 'Collapse all');
  const tree = h('div', { class: 'tree-scroll', id: 'tree-container', role: 'tree', 'aria-label': 'Trace spans' }, h('div', { class: 'empty-inline' }, '—'));
  const detail = h('div', { class: 'detail-pane', id: 'trace-detail-pane' }, h('div', { class: 'placeholder' }, 'Select a node in the tree'));
  const sp1 = h('div', { class: 'splitter', id: 'splitter-aside', role: 'separator', 'aria-orientation': 'vertical', tabindex: '0', title: 'Drag (or ← →) to resize', 'aria-label': 'Resize trace list' });
  const sp2 = h('div', { class: 'splitter', id: 'splitter-detail', role: 'separator', 'aria-orientation': 'vertical', tabindex: '0', title: 'Drag (or ← →) to resize', 'aria-label': 'Resize detail pane' });
  const listPanel = h('div', { class: 'card traces-list' },
    h('div', { class: 'traces-filters' }, h('div', { class: 'full' }, fUser), fStatus,
      h('div', { class: 'row' }, h('label', { class: 'check', for: 'filter-errors' }, fErrors, 'errors'), h('label', { class: 'check', for: 'filter-live' }, fLive, 'live'), refreshBtn)),
    list);
  // The usage aside (tokens and cost of every LLM call in this trace): opened with the Usage button, remembered per browser.
  let usageOpen = false;
  try { usageOpen = localStorage.getItem('pai.traces.usage') === '1'; } catch { /* storage blocked: closed */ }
  const usagePanel = h('aside', { class: 'goal-usage hidden', id: 'trace-usage', 'aria-label': 'Usage of this trace' });
  const usageBtn = btn('Usage', { ic: 'coins', size: 'sm', title: 'Tokens and cost of the LLM calls in this trace', onclick: () => {
    usageOpen = !usageOpen;
    try { localStorage.setItem('pai.traces.usage', usageOpen ? '1' : '0'); } catch { /* ignore */ }
    renderUsage();
  } });
  usageBtn.id = 'btn-trace-usage';
  const planPanel = h('div', { class: 'plan-table hidden', id: 'trace-plan', 'aria-label': 'Plan versus what happened' });
  // Overview (what the request did, one page) or Spans (the tree and its detail pane). Remembered per browser.
  let view = 'overview';
  try { const v = localStorage.getItem(LS_VIEW); view = v === 'spans' || v === 'script' || (v === 'raw' && quiet) ? v : 'overview'; } catch { /* storage blocked: overview */ }
  let chain = { forId: null, linked: [], truncated: false, failed: false };
  const overviewPanel = h('div', { class: 'trace-overview hidden', id: 'trace-overview', role: 'tabpanel', 'aria-label': 'Overview of this request' });
  const viewTab = (id, label, title) => h('button', { class: 'tab', type: 'button', role: 'tab', id: `trace-view-${id}`, title, 'aria-selected': String(view === id), onclick: () => setView(id) }, label);
  const viewTabs = h('div', { class: 'tabs trace-views hidden', role: 'tablist', 'aria-label': 'Trace view' },
    viewTab('overview', 'Overview', 'Tool calls, model calls, memory, tasks and what the planner saw, on one page'),
    viewTab('script', 'Script', 'The script of this request: the lines that run now, and the values each call got'),
    viewTab('spans', 'Spans', 'The span tree and the detail of each span'),
    quiet ? viewTab('raw', 'Raw', 'Every recorded event of this trace as JSON') : null);
  const script = createScriptPanel({ onOpen: (nodeId) => openSpan(selectedTraceId, nodeId) });
  const rawPanel = h('div', { class: 'q-trace-raw hidden', id: 'trace-raw', role: 'tabpanel', 'aria-label': 'Raw events of this trace' });
  const traceBody = h('div', { class: 'trace-body' }, h('div', { class: 'tree-pane' }, h('div', { class: 'tree-toolbar' }, tSearch, expandBtn, collapseBtn, usageBtn), tree), sp2, detail, usagePanel);
  const crumb = quiet ? h('nav', { class: 'q-crumb', 'aria-label': 'Breadcrumb' },
    h('button', { type: 'button', class: 'linkish', id: 'trace-back', onclick: () => closeTrace() }, icon('chevron'), 'Traces'), h('span', { class: 'faint' }, '/'), h('code', { id: 'trace-crumb-id' })) : null;
  const detailPanel = h('div', { class: 'card traces-detail' }, crumb, head, stats, whyPanel, viewTabs, overviewPanel, script.el, planPanel, rawPanel, traceBody);
  const root = h('div', { class: quiet ? 'page fit traces q-traces q-list-mode' : 'traces', id: 'view-traces-root' }, listPanel, sp1, detailPanel);
  if (quiet) {
    // One filter bar above the table: search, status segments (they drive the same #filter-status select), user, errors only.
    fStatus.classList.add('hidden'); fLive.closest?.('label')?.classList.add('hidden');
    const seg = h('div', { class: 'q-seg', role: 'group', 'aria-label': 'Status' }, [['', 'All'], ['running', 'Running'], ['completed', 'Completed'], ['failed', 'Failed']].map(([v, l]) =>
      h('button', { type: 'button', class: 'q-seg-btn', 'data-status': v, 'aria-pressed': String(fStatus.value === v), onclick: () => {
        fStatus.value = v; seg.querySelectorAll('button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.status === v))); loadTraces();
      } }, l)));
    const search = h('input', { class: 'input', id: 'trace-search', placeholder: 'Search goals, ids and users…', 'aria-label': 'Search traces by goal, id or user', oninput: (e) => { textQuery = e.target.value; renderList(); } });
    fUser.placeholder = 'user_id';
    const count = h('span', { class: 'q-count faint', id: 'trace-count' });
    const bar = h('div', { class: 'q-filterbar' }, h('div', { class: 'search q-search' }, icon('search'), search), seg,
      h('label', { class: 'q-userfield' }, h('span', { class: 'faint' }, 'User'), fUser), h('label', { class: 'check q-check', for: 'filter-errors' }, fErrors, 'With errors only'),
      fStatus, h('label', { class: 'check hidden', for: 'filter-live' }, fLive, 'live'), count);
    listPanel.replaceChildren(list);
    listPanel.classList.add('fit-card'); list.classList.add('fit-scroll');   // only the rows scroll, as on Tasks
    root.prepend(bar);
    list.removeAttribute('role');
  }
  container.append(root);
  const unsplit = [
    splitter(sp1, listPanel, LS_ASIDE, { min: 220, max: () => Math.max(300, window.innerWidth - 420), invert: false }),
    splitter(sp2, detail, LS_DETAIL, { min: 260, max: () => Math.max(300, window.innerWidth - 500), invert: true })];

  // ---------------------------------------------------------------- list
  async function loadTraces() {
    const my = ++seq;
    const q = { limit: 200 };
    if (fUser.value) q.user_id = fUser.value;
    if (fStatus.value) q.status = fStatus.value;
    if (fErrors.checked) q.has_error = 'true';
    try {
      const data = await api('GET', '/system/traces', { params: q });
      if (!alive || my !== seq) return;
      traces = data.traces || [];
      ctx.store.set({ tracesTotal: traces.length });
      renderList();
    } catch (e) { if (alive && my === seq) { clear(list); list.append(errorState(e, loadTraces)); } }
  }
  const scheduleList = () => { clearTimeout(listTimer); listTimer = setTimeout(loadTraces, 400); };

  // Rebuilding the list must not throw the user back to the top (live events refresh it often).
  function renderList() { preserveScroll(list, buildList); }
  function buildList() {
    clear(list);
    if (quiet) { buildQuietList(); return; }
    if (!traces.length) { list.append(h('div', { class: 'empty-inline' }, 'No traces yet')); return; }
    for (const t of traces) {
      const row = h('button', { class: 'trace-row', type: 'button', role: 'option', 'aria-selected': String(selectedTraceId === t.trace_id), 'data-id': t.trace_id, onclick: () => selectTrace(t.trace_id) },
        h('div', { class: 'top' }, h('span', {}, statusChip(t.status), t.mode === 'voice' ? h('span', { class: 'chip running chip-gap-l', title: 'Started by voice' }, 'voice') : null), h('span', { class: 'time' }, fmtEpoch(t.started_at))),
        h('div', { class: 'goal' }, (t.goal || t.user_id || '(anonymous)').slice(0, 80)),
        h('div', { class: 'meta' }, h('span', {}, `${t.event_count} events`), t.error_count ? h('span', { class: 'e' }, `${t.error_count} err`) : null,
          t.has_llm ? h('span', { class: 'l', title: 'LLM calls' }, icon('chat')) : null,
          t.total_tokens ? h('span', { class: 'k', title: 'Tokens used' }, `${fmtTokens(t.total_tokens)} tok`) : null,
          t.cost_usd ? h('span', { class: 'c', title: 'Cost of the LLM calls' }, fmtCost(t.cost_usd)) : null, t.has_tool ? h('span', { class: 't', title: 'Tool calls' }, icon('wrench')) : null, h('span', {}, fmtMs(t.duration_ms))));
      row.querySelectorAll('svg').forEach((s) => { s.style.width = '13px'; s.style.height = '13px'; });
      list.append(row);
    }
  }

  function buildQuietList() {
    const shown = filterTraces(traces, textQuery);
    const count = document.getElementById('trace-count');
    if (count) count.textContent = `${shown.length === traces.length ? traces.length : `${shown.length} of ${traces.length}`} trace${traces.length === 1 ? '' : 's'} · newest first`;
    if (!shown.length) { list.append(h('div', { class: 'empty-inline' }, traces.length ? 'No trace matches the search' : 'No traces yet')); return; }
    const open = (t) => selectTrace(t.trace_id);
    list.append(h('table', { class: 'data q-trace-table' },
      h('thead', {}, h('tr', {}, ['Status', 'Goal', 'User', 'Started', 'Duration', 'LLM calls', 'Cost', ''].map((x, i) => h('th', { class: i >= 4 && i <= 6 ? 'num' : '' }, x)))),
      h('tbody', {}, shown.map((t) => h('tr', { class: 'trace-row clickable', tabindex: '0', 'data-id': t.trace_id, 'aria-selected': String(selectedTraceId === t.trace_id),
        onclick: () => open(t), onkeydown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(t); } } },
        h('td', {}, h('span', { class: `q-dot-status ${t.status}` }, t.status)),
        h('td', {}, h('div', { class: 'q-goal', title: t.goal || t.name || '' }, (t.goal || t.name || '(no goal)').slice(0, 90)), h('div', { class: 'q-sub mono' }, traceSubline(t))),
        h('td', { class: 'faint', title: t.user_id || '' }, t.user_id || '—'),
        h('td', { class: 'faint' }, fmtDayTime(t.started_at)),
        h('td', { class: 'num' }, t.duration_ms == null ? '—' : fmtMs(t.duration_ms)),
        h('td', { class: 'num' }, t.llm_calls ? String(t.llm_calls) : t.has_llm ? '—' : '0'),
        h('td', { class: 'num' }, t.cost_usd ? fmtCost(t.cost_usd) : '—'),
        h('td', { class: 'q-chev' }, icon('chevron')))))));
  }
  /** Quiet look: back from a trace's page to the list. */
  function closeTrace() {
    selectedTraceId = null; summary = null; events = []; flat = [];
    root.classList.add('fit', 'q-list-mode'); root.classList.remove('q-detail-mode');
    ctx.replace?.('traces'); renderList();
  }

  // ---------------------------------------------------------------- one trace
  async function fetchTrace(id) {
    const data = await api('GET', `/system/traces/${id}`);
    summary = data.summary; events = data.events || []; flat = buildFlatTree(events);
  }
  async function selectTrace(id) {
    selectedTraceId = id; selectedNodeId = null;
    if (quiet) {
      root.classList.remove('fit', 'q-list-mode'); root.classList.add('q-detail-mode'); ctx.replace?.(`traces/${id}`);
      const c = document.getElementById('trace-crumb-id'); if (c) c.textContent = id;
      clear(rawPanel); rawPanel.classList.add('hidden');
    }
    list.querySelectorAll('.trace-row').forEach((r) => r.setAttribute('aria-selected', String(r.dataset.id === id)));
    clear(head); head.append(h('div', { class: 'faint', role: 'status' }, 'Loading trace…')); clear(whyPanel); whyPanel.classList.add('hidden');
    stats.classList.add('hidden'); usagePanel.classList.add('hidden'); planPanel.classList.add('hidden'); viewTabs.classList.add('hidden'); clear(overviewPanel); script.el.classList.add('hidden'); script.close();
    clear(tree); tree.append(h('div', { class: 'empty-inline' }, 'Loading…'));
    clear(detail); detail.append(h('div', { class: 'placeholder' }, 'Select a node in the tree'));
    try {
      await fetchTrace(id);
      if (!alive || selectedTraceId !== id) return;
      expanded = defaultExpanded(flat);
      renderHead(); renderStats(); renderPlan(); renderUsage(); renderTree(); applyView();
      loadChain(id);
    } catch (e) { clear(head); head.append(h('div', { class: 'err-text', role: 'alert' }, e.message)); }
  }
  // One refresh at a time, and while events keep coming still one every 300 ms (slower for a trace that takes long to
  // load): a busy request must not push its own refresh away with every event.
  function scheduleTraceRefresh(delay = 300) {
    if (traceTimer) { traceAgain = true; return; }
    traceTimer = setTimeout(async () => {
      const began = performance.now(); traceAgain = false;
      await refreshTrace();
      traceTimer = null;
      if (alive && traceAgain) scheduleTraceRefresh(Math.max(300, 3 * (performance.now() - began)));
    }, delay);
  }
  async function refreshTrace() {
    const id = selectedTraceId; if (!id) return;
    const keep = new Set(expanded); const sel = selectedNodeId;
    try {
      await fetchTrace(id);
      if (!alive || id !== selectedTraceId) return;
      expanded = keep; renderHead(); renderStats(); renderPlan(); renderUsage(); renderTree();
      if (view === 'script') script.update(id, events);
      if (sel) preserveScroll(detail, () => renderDetail(sel));
      loadChain(id);
    } catch { /* next event retries */ }
  }

  // Download the whole trace (cut values restored) as one JSON file, for bug reports.
  async function downloadTrace(button) {
    const id = selectedTraceId; if (!id) return;
    button.disabled = true;
    try {
      const data = await api('GET', `/system/traces/${id}/export`);
      const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
      const a = h('a', { href: url, download: `pai-trace-${id}.json` }); document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 2000);
    } catch (e) { ctx.toast(`Download failed: ${e.message}`, 'error'); } finally { button.disabled = false; }
  }
  // Why did this fail? Deterministic root-cause analysis of the stored trace (GET /system/traces/{id}/diagnose).
  async function showWhy(button) {
    const id = selectedTraceId; if (!id) return;
    button.disabled = true;
    try {
      const r = diagnosisRows(await api('GET', `/system/traces/${id}/diagnose`));
      if (id !== selectedTraceId) return;
      clear(whyPanel);
      put(whyPanel, h('div', { class: 'section-title' }, 'Why did this fail?'),
        h('div', { class: `why-headline why-${r.tone}` }, r.headline),
        h('div', { class: 'faint' }, 'Confidence: ', r.confidence),
        r.evidence.length ? h('ul', { class: 'why-evidence' }, r.evidence.map((e) => h('li', {}, e))) : null,
        r.path.length > 1 ? h('div', { class: 'faint' }, 'Path: ', r.path.map((n, i) => [i ? ' → ' : '', h('code', {}, n)]).flat()) : null,
        r.alternatives.length ? h('details', {}, h('summary', {}, `${r.alternatives.length} other possibilit${r.alternatives.length === 1 ? 'y' : 'ies'}`),
          h('ul', {}, r.alternatives.map((a) => h('li', {}, h('code', {}, a.code), ` (${a.strength}) ${a.message} `, ...(a.evidence || []).map((e) => h('div', { class: 'faint' }, e)))))) : null,
        r.alsoFailed.length ? h('div', { class: 'faint' }, 'Also failed: ', r.alsoFailed.join(', ')) : null);
      whyPanel.classList.remove('hidden');
    } catch (e) { ctx.toast(`Diagnosis failed: ${e.message}`, 'error'); } finally { button.disabled = false; }
  }
  function renderHead() {
    clear(head);
    if (!summary) { head.append(h('div', { class: 'faint' }, 'No summary')); return; }
    if (quiet) { renderQuietHead(); return; }
    put(head, h('h2', {}, h('span', { class: 'play', 'aria-hidden': 'true' }, '▶'), summary.name, statusChip(summary.status)),
      summary.goal ? h('div', { class: 'goalq' }, `“${summary.goal}”`) : null,
      h('div', { class: 'sub' }, h('span', {}, 'trace ', h('code', {}, summary.trace_id)), h('span', {}, 'user ', h('code', {}, summary.user_id || '—')),
        h('span', {}, fmtEpoch(summary.started_at)), h('span', {}, fmtMs(summary.duration_ms)), h('span', {}, `${summary.event_count} events`),
        (summary.status === 'failed' || summary.error_count > 0 ? (() => { const b = btn('Why did this fail?', { ic: 'search', size: 'sm', variant: 'ghost', title: 'Explain the failure from what was recorded (no model call)' }); b.id = 'btn-trace-why'; b.addEventListener('click', () => showWhy(b)); return b; })() : null),
        (() => { const b = btn('Ask AI', { ic: 'chat', size: 'sm', variant: 'ghost', title: 'Ask the AI about this request (read-only)' }); b.id = 'btn-trace-ai'; b.addEventListener('click', () => ctx.openAi(summary.trace_id)); return b; })(),
        (() => { const b = btn('Complete graph', { ic: 'dags', size: 'sm', variant: 'ghost', title: 'Open the complete causal graph of this request in the Graph tab' }); b.id = 'btn-trace-graph'; b.addEventListener('click', () => ctx.navigate(`graph/${summary.trace_id}`)); return b; })(),
        (() => { const b = btn('Download', { ic: 'code', size: 'sm', variant: 'ghost', title: 'Download this trace as JSON (full values included)' }); b.id = 'btn-trace-download'; b.addEventListener('click', () => downloadTrace(b)); return b; })()));
  }
  function renderQuietHead() {
    const failed = summary.status === 'failed' || summary.error_count > 0;
    const pv = planVsReality(flat);
    const tile = statusTile(summary.status);
    const why = failed ? (() => { const b = btn('Why did this fail?', { ic: 'info', variant: 'primary', title: 'Explain the failure from what was recorded (no model call)' }); b.id = 'btn-trace-why'; b.addEventListener('click', () => showWhy(b)); return b; })() : null;
    const ai = btn('Ask AI', { ic: 'sparkle', title: 'Ask the AI about this request (read-only)' }); ai.id = 'btn-trace-ai'; ai.addEventListener('click', () => ctx.openAi(summary.trace_id));
    const graph = btn('', { ic: 'dags', title: 'Open the complete causal graph of this request in the Graph tab', ariaLabel: 'Complete graph' }); graph.id = 'btn-trace-graph'; graph.addEventListener('click', () => ctx.navigate(`graph/${summary.trace_id}`));
    const dl = btn('', { ic: 'code', title: 'Download this trace as JSON (full values included)', ariaLabel: 'Download' }); dl.id = 'btn-trace-download'; dl.addEventListener('click', () => downloadTrace(dl));
    put(head, h('div', { class: 'q-trace-head' },
      h('span', { class: `q-mark tone-${tile.tone}`, 'aria-hidden': 'true' }, icon(tile.ic)),
      h('div', { class: 'q-trace-title' }, h('h2', {}, summary.goal || summary.name),
        h('div', { class: 'faint' }, traceHeadline(summary, pv?.rows, fmtDayTime(summary.started_at)), summary.goal ? h('span', { class: 'mono' }, ` · ${summary.name}`) : null)),
      h('div', { class: 'q-trace-actions' }, why, ai, graph, dl)));
  }

  // ---------------------------------------------------------------- overview
  function setView(v) {
    view = v;
    try { localStorage.setItem(LS_VIEW, v); } catch { /* ignore */ }
    applyView();
  }
  function applyView() {
    const ov = view === 'overview'; const raw = view === 'raw'; const sc = view === 'script';
    viewTabs.classList.remove('hidden');
    viewTabs.querySelectorAll('.tab').forEach((t) => t.setAttribute('aria-selected', String(t.id === `trace-view-${view}`)));
    overviewPanel.classList.toggle('hidden', !ov);
    script.el.classList.toggle('hidden', !sc);
    if (!sc) script.close();
    traceBody.classList.toggle('hidden', ov || raw || sc);
    rawPanel.classList.toggle('hidden', !raw);
    if (raw) { planPanel.classList.add('hidden'); renderRaw(); return; }
    if (ov || sc) planPanel.classList.add('hidden'); else renderPlan();
    if (ov) renderOverviewPanel();
    if (sc) script.update(selectedTraceId, events);
  }
  // Linked traces (an agent's tool calls, the agent run a request started, the run a tool call belongs to) come from
  // GET /system/traces/{id}/chain; the overview shows the trace alone until they arrive, or if they cannot be loaded.
  async function loadChain(id) {
    try {
      const data = await api('GET', `/system/traces/${encodeURIComponent(id)}/chain`);
      if (!alive || id !== selectedTraceId) return;
      chain = { forId: id, linked: data.linked || [], truncated: !!data.truncated, failed: false };
    } catch {
      if (!alive || id !== selectedTraceId) return;
      chain = { forId: id, linked: [], truncated: false, failed: true };
    }
    if (view === 'overview') renderOverviewPanel();
  }
  function renderOverviewPanel() {
    if (!summary) return;
    const linked = chain.forId === selectedTraceId ? chain.linked : [];
    const ov = buildOverview(events, { traceId: selectedTraceId, linked });
    const note = chain.forId !== selectedTraceId ? 'Looking for linked traces…'
      : chain.failed ? 'Linked traces could not be loaded: showing this trace alone.'
        : chain.truncated ? 'Only the first linked traces are included.' : null;
    preserveScroll(overviewPanel, () => { clear(overviewPanel); renderOverview(overviewPanel, ov, { onOpen: openSpan, onOpenTrace: (tid) => selectTrace(tid), chainNote: note }); });
  }
  // A row of the overview opens its span in the tree (in its own trace when it came from a linked one).
  async function openSpan(traceId, nodeId) {
    if (traceId && traceId !== selectedTraceId) await selectTrace(traceId);
    if (!flat.some((e) => e.node.id === nodeId)) return;
    const parentOf = new Map(flat.map((e) => [e.node.id, e.node.parentId]));
    for (let p = parentOf.get(nodeId); p; p = parentOf.get(p)) expanded.add(p);
    setView('spans');
    selectNode(nodeId);
    tree.querySelector(`.tree-row[data-id="${CSS.escape(nodeId)}"]`)?.scrollIntoView({ block: 'center' });
  }

  /** Quiet look's Raw tab: the summary and every event as JSON (values as stored, already masked). */
  function renderRaw() {
    clear(rawPanel);
    const text = JSON.stringify({ summary, events }, null, 2);
    put(rawPanel, h('div', { class: 'q-raw-head' }, h('span', { class: 'faint' }, `${events.length} events`), copyTextButton(() => text)), codeBlock(text, { cls: 'q-raw-code' }));
  }
  function renderStats() {
    if (quiet) { renderQuietStats(); return; }
    const st = traceStats(events);
    const chip = (cls, label, value) => h('span', { class: `stat-chip ${cls}` }, label, ' ', h('b', {}, value));
    clear(stats);
    put(stats, chip('', 'Duration', fmtMs(summary?.duration_ms)), chip('', 'Spans', st.spans),
      chip('llm', 'LLM', `${st.llmCount}${st.llmMs ? ` · ${fmtMs(st.llmMs)}` : ''}`), chip('tool', 'Tools', `${st.toolCount}${st.toolMs ? ` · ${fmtMs(st.toolMs)}` : ''}`),
      summary?.total_tokens ? chip('llm', 'Tokens', fmtTokens(summary.total_tokens)) : null,
      summary?.cost_usd ? chip('cost', 'Cost', fmtCost(summary.cost_usd)) : null,
      (() => { const r = retrievalSummary(events); return r ? chip('good', 'Retrieval', `saved ${fmtTokens(r.saved)} tok · ${r.pct}%${r.by ? ` · ${r.by}` : ''}${r.replans ? ` · ${r.replans} re-plan` : ''}`) : null; })(),
      (() => { const r = repeatSummary(events); return r ? chip('warn', 'Repeated data', `${r.count} value(s) · ${(r.bytes / 1024).toFixed(1)} KB written more than once`) : null; })(),
      st.errorCount ? chip('err', 'Errors', st.errorCount) : null);
    stats.classList.remove('hidden');
  }

  function renderQuietStats() {
    const st = traceStats(events);
    const pv = planVsReality(flat);
    const cell = (label, value, cls = '') => h('div', { class: `q-stat-cell ${cls}` }, h('div', { class: 'faint' }, label), h('b', {}, value));
    clear(stats);
    put(stats, cell('Status', summary ? summary.status.charAt(0).toUpperCase() + summary.status.slice(1) : '—', `st-${summary?.status || ''}`),
      cell('Duration', fmtMs(summary?.duration_ms)), cell('Steps', stepSummary(pv?.rows)), cell('LLM calls', String(st.llmCount)),
      cell('Tokens', summary?.total_tokens ? summary.total_tokens.toLocaleString() : '—'), cell('Cost', summary?.cost_usd ? fmtCost(summary.cost_usd) : '—'));
    stats.classList.add('q-statstrip'); stats.classList.remove('hidden');
  }

  // What the planner decided versus what happened to each step: status, device, time, error. Click a row to open its span.
  function renderPlan() {
    const pv = planVsReality(flat);
    clear(planPanel);
    if (!pv || !pv.rows.length || view === 'overview' || view === 'script') { planPanel.classList.add('hidden'); return; }
    planPanel.classList.remove('hidden');
    const fmtParams = (p) => { const t = JSON.stringify(p); return t.length > 60 ? `${t.slice(0, 57)}…` : t; };
    put(planPanel, h('div', { class: 'section-title' }, `Plan ${pv.planId || ''} — ${pv.rows.length} step${pv.rows.length === 1 ? '' : 's'}`),
      h('table', { class: 'data plan-rows' },
        h('thead', {}, h('tr', {}, ['Step', 'Capability', 'Parameters', 'Device', 'Status', 'Time', 'Error'].map((x) => h('th', {}, x)))),
        h('tbody', {}, pv.rows.map((r) => h('tr', { class: r.nodeId ? 'clickable' : '', tabindex: r.nodeId ? '0' : null, title: r.dependsOn.length ? `depends on ${r.dependsOn.join(', ')}` : '',
          onclick: () => r.nodeId && selectNode(r.nodeId), onkeydown: (e) => { if (r.nodeId && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); selectNode(r.nodeId); } } },
          h('td', {}, h('code', {}, r.id)), h('td', {}, r.capability || '—'), h('td', { class: 'mono faint', title: JSON.stringify(r.parameters) }, fmtParams(r.parameters)),
          h('td', {}, r.deviceId ? h('code', {}, r.deviceId.slice(0, 8)) : '—'),
          h('td', {}, r.status === 'not run' ? h('span', { class: 'faint' }, 'not run') : statusChip(r.status)),
          h('td', { class: 'num' }, r.durationMs == null ? '—' : fmtMs(r.durationMs)),
          h('td', { class: 'err-text', title: r.error || '' }, r.error ? (r.error.length > 90 ? `${r.error.slice(0, 87)}…` : r.error) : ''))))));
  }

  // Clicking a span, expanding, filtering and live refreshes all rebuild the rows: keep the scroll
  // position, and keep keyboard focus on the row the user was on (rebuilding would drop it to <body>).
  // Tokens and cost of every LLM call in this goal (planner, chat, agents and calls made while running tools).
  function renderUsage() {
    const calls = llmCallsFromEvents(events);
    const speech = speechStepsFromEvents(events);
    const has = calls.length > 0 || speech.length > 0;
    clear(usagePanel);
    usageBtn.disabled = !has;
    usageBtn.setAttribute('aria-pressed', String(usageOpen && has));
    usageBtn.classList.toggle('active', usageOpen && has);
    if (!has || !usageOpen) { usagePanel.classList.add('hidden'); return; }
    usagePanel.classList.remove('hidden');
    const t = totalsOf(calls);
    const speechCost = speech.reduce((a, x) => a + (x.cost_usd ?? 0), 0);
    const speechUnpriced = speech.filter((x) => x.cost_usd == null).length;
    const labels = calls.map(callLabel);
    const titles = calls.map((c, i) => `${labels[i]}\n${c.model}${c.span ? ` · in ${c.span}` : ''}`);
    const costs = calls.map((c) => c.cost_usd ?? 0);
    const sw = (cls, text) => h('span', {}, h('span', { class: `sw ${cls}` }), text);
    put(usagePanel,
      h('div', { class: 'usage-head' }, h('h3', { class: 'card-title' }, 'Usage'),
        btn('', { ic: 'close', size: 'sm', title: 'Hide usage', onclick: () => { usageOpen = false; try { localStorage.setItem('pai.traces.usage', '0'); } catch { /* ignore */ } renderUsage(); } })),
      h('div', { class: 'usage-totals' },
        h('div', {}, h('b', {}, String(t.calls)), ' call', t.calls === 1 ? '' : 's'), h('div', {}, h('b', {}, fmtTokens(t.total)), ' tokens'),
        h('div', {}, h('b', {}, fmtCost(t.cost + speechCost)), t.unpriced + speechUnpriced ? ` (+${t.unpriced + speechUnpriced} unpriced)` : '')),
      speech.length ? h('div', {}, h('div', { class: 'faint' }, 'Speech (billed per second of audio / per character)'),
        h('table', { class: 'data usage-calls' }, h('thead', {}, h('tr', {}, ['Step', 'Model', 'Units', 'Cost'].map((x, i) => h('th', { class: i > 1 ? 'num' : '' }, x)))),
          h('tbody', {}, speech.map((x) => h('tr', { title: x.error || '' }, h('td', {}, x.kind, x.error ? ' ⚠' : ''), h('td', { class: 'mono' }, x.model || '—'),
            h('td', { class: 'num' }, x.units == null ? '—' : `${Number(x.units.toFixed(2))} ${x.unit === 'seconds' ? 's' : 'ch'}`), h('td', { class: 'num' }, x.cost_usd == null ? '—' : fmtCost(x.cost_usd))))))) : null,
      ...(!calls.length ? [] : [h('div', {}, h('div', { class: 'faint' }, 'Tokens per call'),
        barChart({ labels, titles, width: 360, height: 150, fmt: fmtTokens, ariaLabel: 'Tokens per LLM call in this trace',
          series: [{ name: 'Prompt', values: calls.map((c) => c.prompt_tokens), cls: 'ch-s0' }, { name: 'Completion', values: calls.map((c) => c.completion_tokens), cls: 'ch-s1' }] }),
        h('div', { class: 'ch-legend' }, sw('ch-s0', 'Prompt'), sw('ch-s1', 'Completion'))),
      h('div', {}, h('div', { class: 'faint' }, 'Cost per call and running total'),
        lineChart({ labels, titles, width: 360, height: 150, fmt: fmtCost, ariaLabel: 'Cost per LLM call and running total for this trace',
          series: [{ name: 'Cost of this call', values: costs, cls: 'ch-s3' }, { name: 'Running total', values: cumulative(costs), cls: 'ch-s2' }] }),
        h('div', { class: 'ch-legend' }, sw('ch-s3', 'Cost of this call'), sw('ch-s2', 'Running total'))),
      h('table', { class: 'data usage-calls' }, h('thead', {}, h('tr', {}, ['Call', 'In', 'Out', 'Cost'].map((x, i) => h('th', { class: i ? 'num' : '' }, x)))),
        h('tbody', {}, calls.map((c, i) => h('tr', { title: titles[i] }, h('td', {}, labels[i]), h('td', { class: 'num' }, fmtTokens(c.prompt_tokens)),
          h('td', { class: 'num' }, fmtTokens(c.completion_tokens)), h('td', { class: 'num' }, c.cost_usd == null ? '—' : fmtCost(c.cost_usd))))))]));
  }

  function renderTree() {
    const hadFocus = tree.contains(document.activeElement);
    const focusId = hadFocus ? document.activeElement.dataset?.id : null;
    preserveScroll(tree, buildTree);
    if (focusId) tree.querySelector(`.tree-row[data-id="${CSS.escape(focusId)}"]`)?.focus({ preventScroll: true });
  }
  function buildTree() {
    clear(tree);
    if (!flat.length) { tree.append(h('div', { class: 'empty-inline' }, 'No events')); return; }
    const rows = visibleRows(flat, expanded, treeFilter);
    tSearch.title = treeFilter.trim() ? `${rows.length} of ${flat.length} nodes match` : 'Matches span names and everything recorded in them (parameters, goal, plan, results, errors)';
    if (!rows.length) { tree.append(h('div', { class: 'empty-inline' }, 'No matches')); return; }
    const { start, totalMs } = traceBounds(events);
    const toggle = (n) => { toggleBranch(n, expanded); renderTree(); };
    for (const { node, depth } of rows) {
      const fam = famOf(node);
      const has = node.children.length > 0;
      const g = barGeometry(node, start, totalMs);
      const fill = h('div', { class: `bar-fill bar-${fam}` }); fill.style.left = `${g.left}%`; fill.style.width = `${g.width}%`;
      const indent = h('span', { class: 'indent' }); indent.style.width = `${depth * 14}px`; indent.style.flex = 'none';
      const chev = h('span', { class: `chev${has ? '' : ' leaf'}`, 'aria-hidden': 'true', onclick: (e) => { e.stopPropagation(); toggle(node); } }, has ? (expanded.has(node.id) ? '▼' : '▶') : '·');
      const row = h('div', { class: `tree-row${node.error ? ' error' : ''}`, role: 'treeitem', tabindex: '0', 'data-id': node.id, 'aria-level': depth + 1, 'aria-selected': String(selectedNodeId === node.id),
        'aria-expanded': has ? String(expanded.has(node.id)) : null, onclick: () => selectNode(node.id),
        onkeydown: (e) => {
          if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); selectNode(node.id); }
          else if (e.key === 'ArrowRight' && has && !expanded.has(node.id)) { e.preventDefault(); toggle(node); }
          else if (e.key === 'ArrowLeft' && has && expanded.has(node.id)) { e.preventDefault(); toggle(node); }
          else if (e.key === 'ArrowDown') { e.preventDefault(); row.nextElementSibling?.focus(); }
          else if (e.key === 'ArrowUp') { e.preventDefault(); row.previousElementSibling?.focus(); }
        } },
        indent, chev, h('span', { class: `tico k-${fam}` }, icon(iconFor(node, fam))), h('span', { class: 'name', title: node.name }, node.name),
        node.incomplete ? statusChip('failed', 'incomplete') : null, h('div', { class: 'bar-track' }, fill), h('span', { class: 'dur' }, fmtMs(node.duration_ms)));
      tree.append(row);
    }
  }

  // ---------------------------------------------------------------- node detail
  function selectNode(id) { selectedNodeId = id; renderTree(); renderDetail(id); }
  // A section shows `data` (a string or any JSON value) either Pretty (indented, JSON inside strings expanded,
  // collapsible tree for objects) or Raw (exactly what was stored). Copy copies what is on screen.
  let prettyMode = true;
  // `full` = the complete texts fetched so far for this trace ({ref: text}); a value the backend cut carries a ref.
  const full = {};
  const fetchFull = async (refs) => {
    await Promise.all(refs.filter((r) => full[r] == null).map(async (r) => {
      full[r] = (await api('GET', `/system/traces/${selectedTraceId}/full/${r}`)).text;
    }));
  };
  const section = (title, source, extra = {}) => {
    let data = restoreFull(source, full);
    const body = h('div', { class: 'section-body' });
    const structured = () => typeof data !== 'string' || prettyText(data) !== data;
    const show = () => {
      clear(body);
      if (!prettyMode) body.append(codeBlock(rawText(data), extra));
      else if (structured()) body.append(h('div', { class: `code jt-wrap ${extra.cls || ''}` }, jsonTree(data)));
      else body.append(codeBlock(data, extra));
    };
    const toggle = btn(prettyMode ? 'Pretty' : 'Raw', { size: 'sm', variant: 'ghost', ic: 'edit', title: 'Switch between pretty and raw view' });
    toggle.setAttribute('aria-pressed', String(prettyMode));
    toggle.addEventListener('click', () => { prettyMode = !prettyMode; toggle.querySelector('span').textContent = prettyMode ? 'Pretty' : 'Raw'; toggle.setAttribute('aria-pressed', String(prettyMode)); show(); });
    // Long values are stored cut (…[+N]); "View complete" fetches the whole text and replaces the cut ones.
    const more = btn('View complete', { size: 'sm', variant: 'ghost', ic: 'chevron', title: 'This value was cut when it was recorded: load the complete text' });   // labelled from the start: an empty-label button gets the fixed-width icon style and the label spilled over its neighbour
    more.hidden = true;
    const refreshMore = () => {
      const refs = [...collectRefs(data)];
      more.hidden = !refs.length;
      more.querySelector('span').textContent = `View complete${refs.length > 1 ? ` (${refs.length})` : ''}`;
    };
    more.addEventListener('click', async () => {
      const refs = [...collectRefs(data)];
      more.disabled = true; more.querySelector('span').textContent = 'Loading…';
      try { await fetchFull(refs); data = restoreFull(data, full); show(); }
      catch (e) { more.querySelector('span').textContent = 'Could not load'; setTimeout(() => { more.disabled = false; refreshMore(); }, 2000); return; }
      more.disabled = false; refreshMore();
    });
    show(); refreshMore();
    return h('div', { class: 'detail-section' },
      h('div', { class: 'section-head' }, h('span', { class: 'section-title' }, title), h('span', { class: 'section-actions' }, more, toggle,
        copyTextButton(() => (prettyMode ? prettyText(data) : rawText(data))))), body);
  };
  const kvs = (pairs) => h('dl', { class: 'kv' }, pairs.map(([k, v]) => [h('dt', {}, k), h('dd', {}, v)]).flat());

  function renderDetail(id) {
    clear(detail);
    const entry = flat.find((t) => t.node.id === id);
    if (!entry) { detail.append(h('div', { class: 'placeholder' }, 'Node not found')); return; }
    const n = entry.node; const fam = famOf(n);
    put(detail, h('div', { class: 'detail-section' },
      h('div', { class: 'detail-title' }, h('span', { class: `tico k-${fam}` }, icon(iconFor(n, fam))), n.name),
      kvs([['Kind', n.kind], ['Started', fmtEpoch(n.startTs)], ['Duration', fmtMs(n.duration_ms)], ['Node ID', h('code', {}, n.id)], n.parentId ? ['Parent', h('code', {}, n.parentId)] : null].filter(Boolean))));
    detail.querySelectorAll('.tico svg').forEach((s) => { s.style.width = '16px'; s.style.height = '16px'; });
    if (n.error) detail.append(section('✖ Error', n.error, { cls: 'err' }));
    if (n.kind === 'llm') llmSections(n); else if (n.kind === 'tool') toolSections(n); else spanSections(n);
  }
  function llmSections(n) {
    const req = n.attributes?.request || {}; const res = n.attributes?.response || {};
    const usage = res.usage || (res.extra && res.extra.usage) || null;
    detail.append(h('div', { class: 'detail-section' }, kvs([['Provider', req.provider || res.provider || '(unknown)'], ['Model', req.model || res.model || '(unknown)']])));
    const cost = res.cost_usd;
    if (usage) detail.append(h('div', { class: 'detail-section' }, h('div', { class: 'section-title' }, 'Token usage & cost'),
      h('div', { class: 'usage-grid four' }, [['Prompt', usage.prompt_tokens], ['Completion', usage.completion_tokens], ['Total', usage.total_tokens],
        ['Cost', cost == null ? '—' : fmtCost(cost)]].map(([l, v]) =>
        h('div', { class: 'usage-chip' }, h('div', { class: 'u-label' }, l), h('div', { class: 'u-value' }, v ?? '—')))),
      res.cost_source || res.route ? h('div', { class: 'faint' }, [res.route ? `role: ${res.route}` : null, res.cost_source ? `cost: ${res.cost_source === 'configured' ? 'tokens × configured price' : 'reported by the provider'}` : (cost == null ? 'cost unknown (no price configured)' : null)].filter(Boolean).join(' · ')) : null));
    const t = llmTiming(res);
    if (Object.values(t).some((v) => v != null)) detail.append(h('div', { class: 'detail-section' }, h('div', { class: 'section-title' }, 'Speed'),
      h('div', { class: 'usage-grid four' }, [['First token', t.ttftMs == null ? '—' : fmtMs(t.ttftMs)], ['Between tokens', t.avgTokenMs == null ? '—' : `${t.avgTokenMs} ms`],
        ['Throughput', t.tokensPerSecond == null ? '—' : `${t.tokensPerSecond} tok/s`], ['Total', fmtMs(n.duration_ms)],
        ['Reasoning time', t.reasoningMs == null ? '—' : fmtMs(t.reasoningMs)], ['Reasoning tokens', t.reasoningTokens == null ? '—' : `${t.reasoningEstimated ? '≈ ' : ''}${t.reasoningTokens}`]].map(([l, v]) =>
        h('div', { class: 'usage-chip' }, h('div', { class: 'u-label' }, l), h('div', { class: 'u-value' }, v)))),
      h('div', { class: 'faint' }, [t.reasoningMs == null && t.reasoningTokens == null ? 'No reasoning was seen or reported.' : null,
        t.reasoningEstimated ? 'The server sent no count of its reasoning tokens: this is its share of the output.' : null, t.firstTextMs == null ? null : `The model thought first: its answer began after ${fmtMs(t.firstTextMs)}.`,
        'Throughput is output tokens over the whole call, waiting included.', t.ttftMs == null ? 'This answer did not arrive as a stream, so its first token is not known.' : null].filter(Boolean).join(' '))));
    const parts = sectionShares(res.prompt_breakdown);
    if (parts.length) {
      const bar = h('div', { class: 'bd-bar', role: 'img', 'aria-label': 'Prompt tokens by part' });
      for (const p of parts) { const seg = h('div', { class: `bd-seg sec-${p.name}`, title: `${p.label}: ${p.tokens} tokens` }); seg.style.width = `${p.pct}%`; bar.append(seg); }
      detail.append(h('div', { class: 'detail-section' }, h('div', { class: 'section-title' }, 'Prompt tokens by part'), bar,
        h('div', { class: 'bd-legend' }, parts.map((p) => h('span', {}, h('span', { class: `dot sec-${p.name}` }), `${p.label} `, h('b', {}, `${fmtTokens(p.tokens)} · ${p.pct.toFixed(0)}%`)))),
        h('div', { class: 'faint' }, 'Estimated split (the provider reports one prompt total); the parts add up to the real prompt tokens.')));
    }
    if (req.prompt) detail.append(section('Prompt', req.prompt, { cls: 'prompt' }));
    if (res.response) detail.append(section('Response', res.response, { cls: 'response' }));
    const other = llmOther(req, res);
    if (Object.keys(other).length) detail.append(section('Other attributes', other));
  }
  function toolSections(n) {
    const call = n.attributes?.call || {}; const result = n.attributes?.result || {};
    detail.append(h('div', { class: 'detail-section' }, kvs([['Capability', call.capability || result.capability || '(unknown)'], ['Plugin', call.plugin || result.plugin || '(unknown)'],
      ['Device', h('code', {}, call.device_id || result.device_id || '(unknown)')]])));
    if (Object.keys(call.parameters || {}).length) detail.append(section('Parameters (input)', call.parameters));
    if (call.frame && Object.keys(call.frame).length) detail.append(section('Frame sent to device', call.frame));
    if (result.result != null && (typeof result.result !== 'object' || Object.keys(result.result).length)) detail.append(section('Result (output)', result.result));
  }
  // Attributes worth their own section (what went in, what came out, the plan), the rest under "Attributes".
  const FEATURED = [['goal', 'Goal'], ['plan', 'Plan'], ['task', 'Task'], ['tasks', 'Tasks'], ['parameters', 'Parameters (input)'],
    ['timing', 'Timing (device vs network)'], ['device_response', 'Device response'], ['frames', 'Frames exchanged'], ['frame', 'Frame'], ['output', 'Result (output)'], ['result', 'Result'], ['verification', 'Verification'], ['error_detail', 'Error details']];
  function spanSections(n) {
    const attrs = { ...(n.attributes || {}) };
    if (!Object.keys(attrs).length) { detail.append(h('div', { class: 'placeholder' }, 'No attributes')); return; }
    const rows = highlightRows(n);
    const shown = shownGroups(attrs);
    if (rows.length) detail.append(h('div', { class: 'detail-section', id: 'span-highlights' }, h('div', { class: 'section-title' }, 'Highlights'),
      kvs(rows.map(([k, v, tone]) => [k, tone ? h('span', { class: `hl-${tone}` }, v) : v])),
      shown.length ? h('details', { class: 'shown-caps', id: 'shown-capabilities' }, h('summary', {}, `Capabilities shown to the planner (${shown.reduce((n2, g) => n2 + g.ids.length, 0)})`),
        shown.map((g) => h('div', { class: 'shown-family' }, h('b', {}, g.family), ' ', h('span', { class: 'mono faint' }, g.ids.map((id) => id.slice(g.family.length + 1)).join(', '))))) : null));
    const steps = selectionSteps(attrs);
    if (steps.length) { detail.append(h('div', { class: 'detail-section', id: 'tool-selection' }, selectionBlock(steps, { open: true }))); delete attrs.steps; }
    for (const [key, title] of FEATURED) {
      if (attrs[key] == null || attrs[key] === '' || (typeof attrs[key] === 'object' && !Object.keys(attrs[key]).length)) continue;
      detail.append(section(title, attrs[key])); delete attrs[key];
    }
    if (Object.keys(attrs).length) detail.append(section('Attributes', attrs));
  }

  // ---------------------------------------------------------------- live
  function startStream() {
    if (stream) return;
    stream = openTraceStream((ev) => { scheduleList(); if (selectedTraceId && ev.trace_id === selectedTraceId) scheduleTraceRefresh(); });
  }
  function stopStream() { stream?.close(); stream = null; }

  await loadTraces();
  if (ctx.param) selectTrace(ctx.param);        // deep link: #/traces/<trace id> (e.g. from a failed task)
  if (fLive.checked) startStream();
  return { unmount() { alive = false; script.close(); stopStream(); clearTimeout(listTimer); clearTimeout(traceTimer); unsplit.forEach((f) => f()); } };
}
