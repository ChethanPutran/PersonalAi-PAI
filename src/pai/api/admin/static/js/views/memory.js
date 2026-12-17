// Memory inspector (dev tools only, PAI-MEM-010): what each memory layer holds for an account, and what every recall returned.
// Read-only. Every stored or recalled string goes on the page through h() children (textContent), never as HTML.
import { h, clear } from '../dom.js';
import { get, api } from '../api.js';
import { btn, toast, callout, pageHead, statusChip, emptyState, codeBlock, copyTextButton } from '../ui.js';
import { isQuiet } from '../look.js';
import { LAYERS, layerLabel, when, countsLine, layerSummary, filterItems, trustKind, recallRows, filteredLine } from '../memory_model.js';

const BASE = '/system/dev/memory';

export async function mount(container) {
  let alive = true; let userId = ''; let tab = 'recalls'; let selectedRecall = null; let search = ''; let semanticQuery = '';
  const page = h('div', { class: 'page memory-page' });
  container.append(page);

  let users;
  try { users = (await get(`${BASE}/users`)).users; } catch (e) {
    page.append(pageHead('Memory', ''), callout('warn', e.status === 404
      ? 'The Memory inspector is only available on a development server with admin.dev_tools switched on.' : `Could not load: ${e.message}`));
    return { unmount() { alive = false; } };
  }
  if (!alive) return { unmount() {} };

  // ---------------------------------------------------------------- controls
  const userSel = h('select', { class: 'select', id: 'mem-user', 'aria-label': 'Account', onchange: (e) => { userId = e.target.value; selectedRecall = null; refresh(); } },
    h('option', { value: '' }, 'All accounts (recalls only)'), users.map((u) => h('option', { value: u.id }, u.display_name ? `${u.display_name} <${u.email}>` : u.email)));
  const searchBox = h('input', { class: 'input', type: 'search', placeholder: 'Filter rows on this page', 'aria-label': 'Filter rows', oninput: (e) => { search = e.target.value; renderBody(); } });
  const summary = h('div', { class: 'mem-bar' });
  const tabs = h('div', { class: 'tabs', role: 'tablist' });
  const body = h('div', { class: 'stack' });
  page.append(pageHead('Memory', 'Read-only view of what every memory layer stores for an account and what each recall returned to a request. Recalled and stored text is data, shown as plain text.',
    btn('Refresh', { ic: 'refresh', onclick: () => refresh() })),
  h('div', { class: 'card' }, h('div', { class: 'card-body stack' }, h('div', { class: 'mem-bar' }, userSel, searchBox), summary)),
  tabs, body);

  const allTabs = [{ id: 'recalls', label: 'Recalls' }, ...LAYERS.map((l) => ({ id: l.id, label: l.label })), { id: 'quarantine', label: 'Refused writes' }];
  function renderTabs() {
    clear(tabs);
    for (const t of allTabs) tabs.append(h('button', { class: 'tab', role: 'tab', type: 'button', 'aria-selected': String(tab === t.id), onclick: () => selectTab(t.id) }, t.label));
  }

  // ---------------------------------------------------------------- data
  let overview = null; let layerData = null; let recalls = []; let quarantined = [];
  const needsUser = () => tab !== 'recalls' && !userId;

  async function loadSummary() {
    clear(summary);
    if (!userId) return;
    try { overview = await get(`${BASE}/overview`, { params: { user_id: userId } }); } catch (e) { summary.append(callout('warn', e.message)); return; }
    for (const l of overview.layers) {
      summary.append(h('button', { class: `card mem-card${tab === l.layer ? ' selected' : ''}`, type: 'button', title: LAYERS.find((x) => x.id === l.layer)?.hint,
        onclick: () => selectTab(l.layer) },
      h('strong', {}, layerLabel(l.layer)), h('div', { class: 'hint' }, layerSummary(l))));
    }
  }

  async function loadBody() {
    layerData = null;
    if (tab === 'recalls') {
      recalls = (await get(`${BASE}/recalls`, { params: { user_id: userId, limit: 100 } })).recalls;
    } else if (tab === 'quarantine') {
      quarantined = userId ? (await get(`${BASE}/quarantine`, { params: { user_id: userId } })).quarantined : [];
    } else if (userId) {
      layerData = await get(`${BASE}/layers/${tab}`, { params: { user_id: userId, limit: 200, q: tab === 'semantic' ? semanticQuery : '' } });
    }
  }

  // A tab shows its own data: fetch it before drawing (drawing first would show the previous tab's rows or nothing).
  async function selectTab(id) {
    tab = id; selectedRecall = null; renderTabs();
    try { await loadBody(); } catch (e) { clear(body); body.append(callout('warn', e.message)); return; }
    if (alive) { loadSummary(); renderBody(); }
  }

  async function refresh() {
    try { await Promise.all([loadSummary(), loadBody()]); } catch (e) { clear(body); body.append(callout('warn', e.message)); return; }
    if (alive) renderBody();
  }

  // ---------------------------------------------------------------- rendering
  const metaBlock = (meta) => (meta && Object.keys(meta).length ? h('details', {}, h('summary', {}, 'metadata'), codeBlock(JSON.stringify(meta, null, 2), { max: 240 })) : null);

  function itemCard(it) {
    return h('div', { class: 'card mem-item' },
      h('div', { class: 'mem-line spread' },
        h('div', { class: 'mem-line' }, it.key ? h('strong', {}, it.key) : null,
          it.importance !== null && it.importance !== undefined ? h('span', { class: 'hint' }, `importance ${it.importance.toFixed(2)}`) : null,
          it.distance !== null && it.distance !== undefined ? h('span', { class: 'hint' }, `distance ${it.distance.toFixed(3)}`) : null,
          it.session_id ? h('span', { class: 'hint' }, ['session ', h('code', {}, it.session_id.slice(0, 8))]) : null),
        h('span', { class: 'hint', title: it.created_at || '' }, when(it.created_at))),
      h('div', { class: 'mem-text' }, it.text), metaBlock(it.metadata));
  }

  function renderRecalls() {
    const rows = recalls.filter((r) => !search || `${r.query} ${r.user_id}`.toLowerCase().includes(search.toLowerCase()));
    const list = h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Recalls'),
      h('span', { class: 'sub' }, 'the latest 200 since the server started; newest first'),
      btn('Clear log', { size: 'sm', onclick: async () => { try { await api('DELETE', `${BASE}/recalls`); selectedRecall = null; refresh(); } catch (e) { toast(e.message, 'error'); } } })),
    rows.length ? h('div', { class: 'table-wrap' }, h('table', { class: 'data', id: 'recalls-table' },
      h('thead', {}, h('tr', {}, ['When', 'Question', 'Got', 'Took', ''].map((c) => h('th', { scope: 'col' }, c)))),
      h('tbody', {}, rows.map((r) => h('tr', { class: selectedRecall === r.id ? 'selected' : '' },
        h('td', {}, when(r.at)), h('td', { class: 'mem-wrap' }, r.query, userId ? null : h('span', { class: 'sub-line' }, h('code', {}, r.user_id.slice(0, 8)))),
        h('td', {}, countsLine(r.counts)), h('td', {}, `${r.duration_ms} ms`),
        h('td', {}, btn('Open', { size: 'sm', onclick: () => { selectedRecall = r.id; renderBody(); } }))))))) : emptyState('No recalls yet', 'Send a chat message: each request recalls memory once for the planner and once for the reply.'));
    body.append(list);
  }

  async function renderRecallDetail() {
    let rec; try { rec = await get(`${BASE}/recalls/${selectedRecall}`); } catch (e) { body.append(callout('warn', e.message)); return; }
    if (!alive) return;
    const rows = recallRows(rec.result);
    const filtered = filteredLine(rec.filtered);
    body.append(h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Recall detail'),
      h('span', { class: 'sub' }, [when(rec.at), ' · ', `${rec.duration_ms} ms`, rec.trace_id ? [' · trace ', h('a', { href: '#traces', title: 'Open Traces and search for this id' }, h('code', {}, rec.trace_id.slice(0, 8)))] : ''])),
    h('div', { class: 'card-body stack' },
      h('div', { class: 'mem-wrap' }, h('strong', {}, 'Question: '), rec.query),
      h('div', { class: 'hint' }, `limit ${rec.limit}${rec.exclude_session ? ' · this session left out' : ''}${rec.include_failed === true ? ' · failed attempts included' : ''}${filtered ? ` · ${filtered}` : ''} · dropped so far: ${rec.dropped_quarantined} quarantined, ${rec.dropped_risky} risky`),
      h('h3', {}, `Found (${rows.length})`),
      rows.length ? h('div', { class: 'stack' }, rows.map((r) => h('div', { class: 'card mem-item' },
        h('div', { class: 'mem-line' }, statusChip('info', layerLabel(r.layer)), statusChip(trustKind(r.trust), r.trust || ''), r.failed ? statusChip('failed', 'failed attempt') : null, r.at ? h('span', { class: 'hint' }, when(r.at)) : null),
        h('div', { class: 'mem-text' }, r.text)))) : h('div', { class: 'empty-inline' }, 'Nothing was recalled.'),
      h('div', { class: 'mem-line spread' }, h('h3', {}, 'Text offered to the prompt'), rec.prompt_block ? copyTextButton(() => rec.prompt_block) : null),
      rec.prompt_block === null || rec.prompt_block === undefined ? h('div', { class: 'hint' }, 'This recall was not formatted for a prompt (a tool read it directly).')
        : rec.prompt_block === '' ? h('div', { class: 'hint' }, 'Empty: no memory block was added to the prompt.') : codeBlock(rec.prompt_block, { max: 420 }))));
  }

  function renderLayer() {
    const l = layerData; const info = LAYERS.find((x) => x.id === tab);
    if (!l) return;
    const head = h('div', { class: 'card-head' }, h('h2', {}, info.label), h('span', { class: 'sub' }, info.hint));
    if (!l.available) { body.append(h('div', { class: 'card' }, head, h('div', { class: 'card-body' }, callout('warn', l.note || 'This layer is not available.')))); return; }
    const parts = [];
    if (tab === 'semantic') {
      const q = h('input', { class: 'input', placeholder: 'Search by meaning (blank = list)', value: semanticQuery, onkeydown: (e) => { if (e.key === 'Enter') { semanticQuery = e.target.value; refresh(); } } });
      parts.push(h('div', { class: 'mem-line' }, q, btn('Search', { size: 'sm', onclick: () => { semanticQuery = q.value; refresh(); } })));
    }
    if (tab === 'procedural') {
      parts.push(l.procedures.length ? h('div', { class: 'table-wrap' }, h('table', { class: 'data' }, h('thead', {}, h('tr', {}, ['Goal', 'Steps', 'Worked', 'Failed', 'Rate', 'Pitfalls'].map((c) => h('th', { scope: 'col' }, c)))),
        h('tbody', {}, l.procedures.filter((p) => !search || `${p.goal_pattern} ${p.steps.join(' ')}`.toLowerCase().includes(search.toLowerCase())).map((p) => h('tr', {},
          h('td', { class: 'mem-wrap' }, p.goal_pattern), h('td', {}, p.steps.map((s) => h('code', {}, s)).flatMap((c, i) => (i ? [' → ', c] : [c]))),
          h('td', { class: 'num' }, String(p.successes)), h('td', { class: 'num' }, String(p.failures)), h('td', { class: 'num' }, `${Math.round(p.success_rate * 100)}%`), h('td', {}, p.pitfalls.join(', '))))))) : emptyState('No procedures yet', 'A procedure is saved after a plan with a few steps ran successfully.'));
    } else if (tab === 'knowledge_graph') {
      parts.push(l.edges.length ? h('div', { class: 'table-wrap' }, h('table', { class: 'data' }, h('thead', {}, h('tr', {}, ['Relation', 'Type', 'Entity', 'Properties'].map((c) => h('th', { scope: 'col' }, c)))),
        h('tbody', {}, l.edges.map((e) => h('tr', {}, h('td', {}, h('code', {}, e.relation)), h('td', {}, e.labels.join(', ')), h('td', {}, e.entity_id || ''), h('td', {}, h('code', { class: 'mem-text' }, JSON.stringify(e.properties)))))))) : emptyState('The graph has nothing for this account', 'Facts the user states are mirrored here as entities and relations.'));
    } else {
      const items = filterItems(l.items, search);
      parts.push(items.length ? h('div', { class: 'stack' }, items.map(itemCard)) : emptyState('Nothing stored', search ? 'No row matches the filter.' : 'This layer holds nothing for this account.'));
    }
    body.append(h('div', { class: 'card' }, head, h('div', { class: 'card-body stack' }, h('div', { class: 'hint' }, `${layerSummary(l)}${l.items.length && l.total > l.items.length ? ` · showing the latest ${l.items.length} (quarantined rows are never listed here, see Refused writes)` : ''}`), parts)));
  }

  function renderBody() {
    clear(body);
    body.classList.toggle('mem-split', isQuiet() && tab === 'recalls' && Boolean(selectedRecall));   // board AdminMemory: the list beside the recall
    if (needsUser()) { body.append(emptyState('Pick an account', 'Stored memory is per account: choose one above.')); return; }
    if (tab === 'recalls') { renderRecalls(); if (selectedRecall) renderRecallDetail(); return; }
    if (tab === 'quarantine') {
      body.append(h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Refused writes'), h('span', { class: 'sub' }, 'what the memory guard would not store since the server started (only a short preview is kept)')),
        quarantined.length ? h('div', { class: 'table-wrap' }, h('table', { class: 'data' }, h('thead', {}, h('tr', {}, ['When', 'Layer', 'Source', 'Why', 'Risk', 'Preview'].map((c) => h('th', { scope: 'col' }, c)))),
          h('tbody', {}, quarantined.map((q) => h('tr', {}, h('td', {}, when(q.at)), h('td', {}, q.layer), h('td', {}, q.source), h('td', {}, q.tags.join(', ')), h('td', { class: 'num' }, q.risk.toFixed(2)), h('td', { class: 'mem-wrap' }, q.preview)))))) : emptyState('Nothing refused', 'No write for this account was blocked.')));
      return;
    }
    renderLayer();
  }

  renderTabs();
  await refresh();
  return { unmount() { alive = false; } };
}
