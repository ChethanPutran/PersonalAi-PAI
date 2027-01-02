// Graph tab: the complete causal graph of one request (GET /system/traces/{id}/graph), plus the diagnosis path
// (GET /system/traces/{id}/diagnose) lit up when the request failed. Read-only; nothing here runs anything.
import { h, s, clear } from '../dom.js';
import { icon } from '../icons.js';
import { get } from '../api.js';
import { statusChip, btn, emptyState, errorState, pageHead } from '../ui.js';
import { fmtDuration, shortId, truncate } from '../format.js';
import { layoutDag, NODE_H } from '../layout.js';
import { nodeCard, arrowDefs } from '../graph_node.js';
import { diagnosisRows } from '../diagnosis.js';
import { isQuiet } from '../look.js';
import { fmtDayTime } from '../quiet_views_model.js';
import { isFullscreen, toggleFullscreen, exitFullscreen } from '../fullscreen.js';
import { computeDisabled, toggleBranch, branchEffect, sharedKept, highlightSets } from '../graph_focus.js';
import { KINDS, DEFAULT_KINDS, isSideEffect, visibleGraph, layoutInput, nodeClass, nodeLabel, edgeClass, hotPath, summarize, timeConstraints, levelLabels } from '../causal_graph.js';

const LEVEL_GUTTER = 64;   // room on the left for the level labels (L2, +1.2 s)

// Element.append(null) would print "null": always go through this.
const put = (el, ...nodes) => { for (const n of nodes.flat()) if (n != null && n !== false) el.append(n); return el; };
const MIN_READABLE_ZOOM = 0.5;
const KIND_LABEL = { goal: 'request', task: 'steps', decision: 'decisions', operation: 'operations (every span)', observation: 'results and errors' };

export async function mount(container, ctx) {
  let alive = true; let seq = 0;
  // Quiet look (board AdminGraph): compact request rows, and "Why did this fail?" plus the node detail as cards in a
  // column beside the canvas instead of a strip above it and a drawer over it.
  const quiet = isQuiet();
  let traces = []; let id = ctx.param || null; let graph = null; let diag = null; let selected = null; let error = null; let loading = false;
  let kinds = new Set(DEFAULT_KINDS); let showSide = true; let lay = null; let vg = null; let view = { x: 0, y: 0, k: 1 }; let drag = null;
  const nodeEls = new Map(); const edgeEls = new Map();
  // exploring: highlight one node's upstream/downstream, switch whole branches off (dimmed). View only, nothing is run.
  const focusBox = h('span', { class: 'row', id: 'focus-chips' });
  let hl = { id: null, down: false, up: false }; let off = { offDown: new Set(), offUp: new Set() }; let disabled = new Set();

  // ---- skeleton
  const list = h('div', { class: 'scroll', role: 'listbox', 'aria-label': 'Requests' });
  const idInput = h('input', { class: 'input', id: 'graph-id', placeholder: 'request id', 'aria-label': 'Request id',
    onkeydown: (e) => { if (e.key === 'Enter') open(e.target.value.trim()); } });
  const listCard = h('div', { class: 'card dag-list' }, h('div', { class: 'card-head' }, h('h2', {}, 'Requests')),
    h('div', { class: 'traces-filters' }, h('div', { class: 'full' }, idInput)), list);
  const title = h('div', { class: 'title' });
  const chips = h('div', { class: 'row' });
  const canvas = h('div', { class: 'dag-canvas', tabindex: '0', role: 'application', 'aria-label': 'Causal graph. Drag to pan, scroll to zoom, arrow keys to pan.' });
  const fsBtn = btn('', { ic: 'expand', size: 'sm', title: 'Full screen (Esc to leave)', onclick: () => toggleFullscreen(stage, onFullscreenChange) });
  fsBtn.id = 'graph-fullscreen';
  const zoom = h('div', { class: 'zoom' }, btn('', { ic: 'plus', size: 'sm', title: 'Zoom in', onclick: () => zoomBy(1.25) }),
    btn('', { ic: 'minus', size: 'sm', title: 'Zoom out', onclick: () => zoomBy(0.8) }), btn('', { ic: 'fit', size: 'sm', title: 'Fit to view', onclick: () => fit() }), fsBtn);
  const banner = h('div', { class: 'graph-why hidden', id: 'graph-why', role: 'region', 'aria-label': 'Why did this fail?' });
  const detail = h('aside', { class: 'dag-detail hidden', id: 'graph-detail', 'aria-label': 'Node details' });
  const stage = quiet ? h('div', { class: 'card dag-stage' }, h('div', { class: 'dag-toolbar' }, title, h('div', { class: 'grow' }), chips), canvas, zoom)
    : h('div', { class: 'card dag-stage' }, h('div', { class: 'dag-toolbar' }, title, h('div', { class: 'grow' }), chips), banner, canvas, zoom, detail);
  const side = quiet ? h('div', { class: 'q-graph-side' }, banner, detail) : null;
  if (quiet) banner.classList.add('card');
  container.append(h('div', { class: `page q-obs${quiet ? ' q-graph' : ''}` }, pageHead('Graph', 'The complete causal graph of one request: its steps, the router’s decisions and, optionally, every traced span. Edges point from cause to effect.'),
    h('div', { class: 'dag-layout' }, listCard, stage, side)));

  // ---- full screen (the whole stage: toolbar, canvas, zoom buttons and the node detail)
  function onFullscreenChange() {
    const on = isFullscreen(stage);
    fsBtn.replaceChildren(icon(on ? 'shrink' : 'expand'));
    fsBtn.title = on ? 'Leave full screen (Esc)' : 'Full screen (Esc to leave)'; fsBtn.setAttribute('aria-label', fsBtn.title);
    fsBtn.setAttribute('aria-pressed', String(on));
    requestAnimationFrame(() => (graph ? fit() : null));         // the canvas changed size: fit the graph to it
  }
  document.addEventListener('fullscreenchange', onFullscreenChange);

  // ---- data
  async function loadList() {
    try {
      const data = await get('/system/traces', { params: { limit: 100 } });
      if (!alive) return; traces = data.traces || []; renderList();
    } catch (e) { if (alive) { clear(list); list.append(errorState(e, loadList)); } }
  }
  function renderList() {
    clear(list);
    if (!traces.length) { list.append(h('div', { class: 'empty-inline' }, 'No requests yet')); return; }
    if (quiet) {
      for (const t of traces) {
        list.append(h('button', { class: 'trace-row q-req-row', type: 'button', role: 'option', 'aria-selected': String(t.trace_id === id), onclick: () => open(t.trace_id) },
          h('div', { class: 'q-req-goal' }, h('span', { class: `q-dot ${t.status}`, 'aria-label': t.status }), h('span', { class: 'q-ellipsis' }, (t.goal || t.name || '(anonymous)').slice(0, 80))),
          h('div', { class: 'q-sub mono' }, `${shortId(t.trace_id, 10)} · ${fmtDayTime(t.started_at).replace(/^Today /, '')}`)));
      }
      return;
    }
    for (const t of traces) {
      list.append(h('button', { class: 'trace-row', type: 'button', role: 'option', 'aria-selected': String(t.trace_id === id), onclick: () => open(t.trace_id) },
        h('div', { class: 'top' }, statusChip(t.status), h('span', { class: 'time' }, shortId(t.trace_id))),
        h('div', { class: 'goal' }, (t.goal || t.user_id || '(anonymous)').slice(0, 80))));
    }
  }
  function open(next) {
    if (!next) return;
    id = next; ctx.replace?.(`graph/${id}`); idInput.value = id; renderList(); load();
  }
  async function load() {
    const my = ++seq; loading = true; error = null; graph = null; diag = null; selected = null;
    hl = { id: null, down: false, up: false }; off = { offDown: new Set(), offUp: new Set() }; disabled = new Set(); renderStage();
    try {
      const g = await get(`/system/traces/${encodeURIComponent(id)}/graph`);
      if (!alive || my !== seq) return;
      graph = g; loading = false; fitted = false; renderStage();
      if (g.failures?.length) {
        try { const d = await get(`/system/traces/${encodeURIComponent(id)}/diagnose`); if (alive && my === seq) { diag = d; renderStage(); } } catch { /* the graph is still useful */ }
      }
    } catch (e) { if (alive && my === seq) { loading = false; error = e; renderStage(); } }
  }

  // ---- stage
  let fitted = false;
  function message(node) { canvas.querySelector('svg.dag-svg')?.remove(); canvas.querySelector('.canvas-msg')?.remove(); canvas.append(h('div', { class: 'canvas-msg' }, node)); }
  function renderChips() {
    clear(chips);
    const counts = graph ? summarize(graph).kinds : {};
    for (const k of KINDS) {
      const b = h('button', { class: 'filter-chip', type: 'button', 'aria-pressed': String(kinds.has(k)), title: `Show or hide ${KIND_LABEL[k]}`,
        onclick: () => { kinds.has(k) ? kinds.delete(k) : kinds.add(k); renderStage(); } }, `${KIND_LABEL[k]}${counts[k] ? ` · ${counts[k]}` : ''}`);
      chips.append(b);
    }
    const nSide = (graph?.nodes || []).filter(isSideEffect).length;
    if (nSide) chips.append(h('button', { class: 'filter-chip', type: 'button', 'aria-pressed': String(showSide),
      title: 'Work done only for its effect (publish, persist, store): nothing reads its result. Shown dimmed; hide it to see the main flow only.',
      onclick: () => { showSide = !showSide; renderStage(); } }, `side effects · ${nSide}`));
    chips.append(btn('Show all', { size: 'sm', variant: 'ghost', title: 'Show every node kind', onclick: () => { kinds = new Set(KINDS); showSide = true; renderStage(); } }));
  }
  function renderStage() {
    clear(title); renderChips(); banner.classList.add('hidden'); clear(banner); detail.classList.add('hidden');
    if (!id) { message(emptyState('Pick a request', 'Choose a request on the left, or paste a request id, to see its graph.', 'dags')); return; }
    if (loading) { message(h('div', { class: 'state' }, h('div', { class: 'skeleton skel-stat' }))); return; }
    if (error) { message(errorState(error, load)); return; }
    if (!graph) return;
    title.append(...[h('code', {}, shortId(id)), h('span', { class: 'chip' }, `${graph.total_nodes} nodes · ${graph.total_edges} edges`),
      graph.failures?.length ? h('span', { class: 'chip failed' }, `${graph.failures.length} failed`) : null,
      btn('Ask AI', { ic: 'chat', size: 'sm', variant: 'ghost', title: 'Ask the AI about this request', onclick: () => ctx.openAi(id) }),
      focusBox,
      graph.truncated ? h('span', { class: 'chip paused', title: 'The server returns at most 400 nodes and 1200 edges: failures and their causes first, then steps.' }, 'truncated') : null].filter(Boolean));    // append(null) would print "null"
    renderDiagnosis();
    canvas.querySelector('.canvas-msg')?.remove();
    vg = visibleGraph(graph, [...kinds], { sideEffects: showSide });
    if (!vg.nodes.length) { message(emptyState('Nothing to show', 'Turn on a node kind above.', 'dags')); return; }
    build();
    renderDetail();
  }
  const hot = () => hotPath(diagRows()?.path);
  const diagRows = () => (diag ? diagnosisRows(diag) : null);

  function renderDiagnosis() {
    const r = diagRows(); if (!r) return;
    banner.classList.remove('hidden');
    if (quiet) {
      put(banner, h('div', { class: 'q-why-head' }, h('span', { class: 'q-why-ic', 'aria-hidden': 'true' }, icon('info')), h('h2', {}, 'Why did this fail?'), h('span', { class: 'faint' }, 'no model call')),
        h('div', { class: 'q-why-headline' }, r.headline),
        h('dl', { class: 'kv rows q-why-kv' }, r.cause ? [h('dt', {}, 'Root cause'), h('dd', {}, h('code', {}, r.cause))] : null,
          h('dt', {}, 'Confidence'), h('dd', { class: r.tone === 'ok' ? 'why-ok' : 'why-warn' }, r.confidence),
          r.path.length ? [h('dt', {}, 'Path'), h('dd', { class: 'mono' }, r.path.join(' → '))] : null),
        r.evidence.length ? [h('div', { class: 'q-why-label' }, 'Evidence'), h('ul', { class: 'q-why-list' }, r.evidence.map((e) => h('li', {}, e)))] : null,
        r.hint ? h('div', { class: 'callout info q-why-fix' }, h('b', {}, 'Suggested fix'), h('div', {}, r.hint)) : null,
        r.alternatives.length ? [h('div', { class: 'q-why-label' }, 'Also considered'), ...r.alternatives.map((a) => h('div', { class: 'faint' }, h('code', {}, a.code), ` · ${a.strength}: ${a.message}`))] : null,
        h('div', { class: 'q-why-actions' }, btn('Ask AI', { size: 'sm', onclick: () => ctx.openAi(id) }),
          h('button', { type: 'button', class: 'linkish', onclick: () => ctx.navigate(`traces/${id}`) }, 'Open trace')));
      return;
    }
    banner.append(h('div', { class: `callout ${r.tone === 'ok' ? 'info' : r.tone === 'warn' ? 'warn' : ''}` },
      h('b', {}, 'Why did this fail? '), r.headline, r.hint ? h('div', { class: 'faint' }, r.hint) : null,
      h('div', { class: 'faint' }, `Confidence: ${r.confidence}${r.path.length ? ' · the cause path is highlighted' : ''}`)));
  }

  function build() {
    canvas.querySelector('svg.dag-svg')?.remove(); nodeEls.clear(); edgeEls.clear();
    const input = layoutInput(vg); lay = layoutDag(input.nodes, input.edges, { constraints: timeConstraints(vg), gutter: LEVEL_GUTTER });
    const path = hot();
    const svg = s('svg', { class: 'dag-svg', role: 'group', 'aria-label': `Causal graph with ${vg.nodes.length} nodes` });
    svg.append(arrowDefs());
    const vp = s('g', { class: 'viewport' }); const edgeLayer = s('g'); const nodeLayer = s('g');
    for (const e of lay.edges) {
      const src = vg.edges.find((x) => x.source === e.source && x.target === e.target);
      const p = s('path', { class: edgeClass(src || {}, path.edges.has(`${e.source}>${e.target}`)), d: e.d });
      p.append(s('title', {}, `${e.source} → ${e.target} (${src?.type || ''}${src?.via ? ', through hidden nodes' : ''}, ${src?.evidence || ''})`));
      edgeEls.set(`${e.source}>${e.target}`, p); edgeLayer.append(p);
    }
    for (const n of vg.nodes) {
      const p = lay.positions[n.id]; if (!p) continue;
      const [t1, t2] = nodeLabel(n);
      const g = s('g', { class: `node-g ${nodeClass(n)}${isSideEffect(n) ? ' side' : ''}${path.ids.has(n.id) ? ' hot' : ''}`, transform: `translate(${p.x},${p.y})`, tabindex: '0', role: 'button', 'aria-label': `${n.kind} ${n.name}, ${n.status}` });
      g.append(...nodeCard({ title: t1, sub: t2, status: n.kind === 'task' || n.kind === 'goal' || String(t2).includes(n.kind) ? n.status : `${n.kind} · ${n.status}`,
        duration: n.duration_ms != null ? fmtDuration(n.duration_ms) : '' }).parts);
      g.addEventListener('click', (ev) => { ev.stopPropagation(); select(n.id); });
      g.addEventListener('keydown', (ev) => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); select(n.id); } });
      nodeEls.set(n.id, g); nodeLayer.append(g);
    }
    // level headers: level number and when the first node of that level started (relative to the first node)
    const levelLayer = s('g', { class: 'levels' });
    // a row per level: a dashed line above it (not above the first) and its label in the gutter on the left
    for (const l of levelLabels(vg, lay.positions)) {
      if (l.layer > 0) levelLayer.append(s('line', { class: 'lvl-line', x1: 8, x2: Math.max(lay.width - 8, 40), y1: l.y - 30, y2: l.y - 30 }));
      levelLayer.append(s('text', { class: 'lvl-label', x: 14, y: l.y + NODE_H / 2 - 4 }, `L${l.layer}`));
      if (l.offset_ms != null) levelLayer.append(s('text', { class: 'lvl-label', x: 14, y: l.y + NODE_H / 2 + 12 }, `+${fmtDuration(l.offset_ms)}`));
    }
    vp.append(levelLayer, edgeLayer, nodeLayer); svg.append(vp); canvas.prepend(svg);
    if (!fitted) { fitted = true; requestAnimationFrame(fit); } else applyView();
    applyFocus();
  }

  // ---- explore: highlight / disable a node's upstream or downstream
  function applyFocus() {
    if (!vg) return;
    disabled = computeDisabled(vg, off.offDown, off.offUp);
    const sets = highlightSets(vg, hl.id, hl);
    const any = hl.id && (hl.down || hl.up);
    nodeEls.forEach((g, id) => {
      g.classList.toggle('off', disabled.has(id));
      g.classList.toggle('hl-anchor', !!any && id === hl.id);
      g.classList.toggle('hl-down', !!any && sets.kinds.get(id) === 'down');
      g.classList.toggle('hl-up', !!any && sets.kinds.get(id) === 'up');
      g.classList.toggle('hl-dim', !!any && !sets.nodes.has(id));
    });
    edgeEls.forEach((p, key) => {
      const [a, b] = key.split('>');
      p.classList.toggle('off', disabled.has(a) || disabled.has(b));
      p.classList.toggle('hl', !!any && sets.edges.has(key));
      p.classList.toggle('hl-dim', !!any && !sets.edges.has(key));
    });
    renderFocusChips();
  }
  function renderFocusChips() {
    clear(focusBox);
    const chips = [];
    const name = (nid) => graph?.nodes.find((n) => n.id === nid)?.name || nid;
    if (hl.id && (hl.down || hl.up)) {
      const what = [hl.up ? 'upstream' : null, hl.down ? 'downstream' : null].filter(Boolean).join(' + ');
      chips.push(h('span', { class: 'chip info', id: 'focus-highlight', title: 'Highlighting the nodes connected to this one' }, `${what} of ${truncate(String(name(hl.id)), 22)} `,
        btn('', { ic: 'close', size: 'sm', variant: 'ghost', title: 'Clear the highlight', onclick: () => { hl = { id: null, down: false, up: false }; applyFocus(); renderDetail(); } })));
    }
    if (off.offDown.size || off.offUp.size) {
      chips.push(h('span', { class: 'chip paused', id: 'focus-disabled', title: 'Nodes switched off (dimmed). A node shared with an enabled branch stays on.' }, `${disabled.size} disabled `,
        btn('', { ic: 'close', size: 'sm', variant: 'ghost', title: 'Enable everything again', onclick: () => { off = { offDown: new Set(), offUp: new Set() }; applyFocus(); renderDetail(); } })));
    }
    put(focusBox, chips);
  }
  function exploreButtons(n) {
    const row = (dir) => {
      const label = dir === 'down' ? 'downstream' : 'upstream';
      const on = hl.id === n.id && hl[dir];
      const eff = branchEffect(vg || { nodes: [], edges: [] }, off, n.id, dir);
      return [
        btn(`${on ? 'Hide' : 'Highlight'} ${label}`, { size: 'sm', variant: on ? '' : 'ghost', ic: 'search', title: `${on ? 'Stop highlighting' : 'Highlight'} every node ${label} of this one`,
          onclick: () => { hl = hl.id === n.id ? { ...hl, [dir]: !hl[dir] } : { id: n.id, down: dir === 'down', up: dir === 'up' }; applyFocus(); renderDetail(); } }),
        btn(`${eff.isOff ? 'Enable' : 'Disable'} ${label}${eff.count ? ` (${eff.count})` : ''}`, { size: 'sm', variant: eff.isOff ? '' : 'ghost', ic: eff.isOff ? 'check' : 'stop',
          title: eff.isOff ? `Switch ${label} of this node back on` : `Switch off this node and ${label === 'downstream' ? 'what only it feeds' : 'what only feeds it'}; nodes shared with an enabled branch stay on until their other branch is off too`,
          onclick: () => { off = toggleBranch(vg, off, n.id, dir, !eff.isOff); applyFocus(); renderDetail(); } }),
      ];
    };
    const kept = [...new Set([...sharedKept(vg, n.id, 'down', disabled), ...sharedKept(vg, n.id, 'up', disabled)])]
      .filter((x) => off.offDown.has(n.id) || off.offUp.has(n.id)).length;
    return h('div', { class: 'explore', id: 'graph-explore' }, h('div', { class: 'section-title' }, 'Explore'),
      h('div', { class: 'explore-row' }, row('down')), h('div', { class: 'explore-row' }, row('up')),
      (off.offDown.has(n.id) || off.offUp.has(n.id)) && kept ? h('div', { class: 'faint' }, `${kept} node(s) stay enabled because another enabled branch also uses them.`) : null,
      disabled.has(n.id) ? h('div', { class: 'faint' }, 'This node is disabled.') : null);
  }

  function select(next) {
    selected = next; nodeEls.forEach((g, k) => g.classList.toggle('selected', k === next)); renderDetail();
  }
  function renderDetail() {
    clear(detail);
    const n = selected && graph?.nodes.find((x) => x.id === selected);
    if (!n) { detail.classList.add('hidden'); return; }
    detail.classList.remove('hidden');
    const rel = (key, other) => (graph.edges || []).filter((e) => e[key] === n.id).map((e) => h('li', {}, h('a', { href: '#', onclick: (ev) => { ev.preventDefault(); if (nodeEls.has(e[other])) select(e[other]); } }, e[other]), ` · ${e.type}${e.evidence !== 'verified_dependency' ? ` (${e.evidence})` : ''}`));
    detail.append(h('div', { class: 'card-head' }, h('h2', {}, truncate(n.name, 40)), btn('', { ic: 'close', size: 'sm', title: 'Close', onclick: () => select(null) })),
      h('div', { class: 'stack graph-detail-body' },
        h('div', {}, h('span', { class: 'chip' }, n.kind), ' ', h('span', { class: `chip ${nodeClass(n)}` }, n.status), n.duration_ms != null ? h('span', { class: 'faint' }, ` ${fmtDuration(n.duration_ms)}`) : null),
        n.error ? h('div', { class: 'callout danger' }, n.error) : null,
        vg ? exploreButtons(n) : null,
        h('div', { class: 'section-title' }, 'Caused by'), h('ul', {}, rel('target', 'source')),
        h('div', { class: 'section-title' }, 'Led to'), h('ul', {}, rel('source', 'target')),
        h('div', { class: 'section-title' }, 'Attributes'), h('pre', { class: 'code' }, JSON.stringify(n.attributes || {}, null, 2))));
  }

  // ---- pan / zoom
  function applyView() { const g = canvas.querySelector('g.viewport'); if (g) g.setAttribute('transform', `translate(${view.x},${view.y}) scale(${view.k})`); }
  function fit() {
    if (!lay || !lay.width) return;
    const r = canvas.getBoundingClientRect(); const kFit = Math.min(r.width / lay.width, r.height / lay.height) * 0.96;
    const k = Math.min(1.15, Math.max(MIN_READABLE_ZOOM, kFit));
    view = { k, x: kFit >= MIN_READABLE_ZOOM ? (r.width - lay.width * k) / 2 : 8, y: Math.max(8, (r.height - lay.height * k) / 2) }; applyView();
  }
  function zoomBy(f, cx, cy) {
    const r = canvas.getBoundingClientRect(); cx ??= r.width / 2; cy ??= r.height / 2;
    const k = Math.min(2.2, Math.max(0.15, view.k * f)); view = { k, x: cx - ((cx - view.x) / view.k) * k, y: cy - ((cy - view.y) / view.k) * k }; applyView();
  }
  canvas.addEventListener('pointerdown', (e) => { if (e.target.closest('.node-g, .zoom')) return; drag = { x: e.clientX - view.x, y: e.clientY - view.y }; canvas.classList.add('panning'); canvas.setPointerCapture?.(e.pointerId); });
  canvas.addEventListener('pointermove', (e) => { if (!drag) return; view.x = e.clientX - drag.x; view.y = e.clientY - drag.y; applyView(); });
  const endDrag = (e) => { drag = null; canvas.classList.remove('panning'); try { canvas.releasePointerCapture(e.pointerId); } catch { /* not captured */ } };
  canvas.addEventListener('pointerup', endDrag); canvas.addEventListener('pointercancel', endDrag);
  canvas.addEventListener('wheel', (e) => { e.preventDefault(); const r = canvas.getBoundingClientRect(); zoomBy(e.deltaY < 0 ? 1.12 : 0.89, e.clientX - r.left, e.clientY - r.top); }, { passive: false });
  canvas.addEventListener('keydown', (e) => {
    const m = { ArrowLeft: [60, 0], ArrowRight: [-60, 0], ArrowUp: [0, 60], ArrowDown: [0, -60] }[e.key];
    if (m) { e.preventDefault(); view.x += m[0]; view.y += m[1]; applyView(); } else if (e.key === '+' || e.key === '=') zoomBy(1.2); else if (e.key === '-') zoomBy(0.83); else if (e.key === '0') fit();
  });
  canvas.addEventListener('click', () => { if (selected) select(null); });

  idInput.value = id || '';
  renderStage(); loadList(); if (id) load();
  return { unmount() { alive = false; seq++; document.removeEventListener('fullscreenchange', onFullscreenChange); if (isFullscreen(stage)) exitFullscreen(stage); } };
}
