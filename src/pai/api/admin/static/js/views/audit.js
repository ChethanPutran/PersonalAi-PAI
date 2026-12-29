// Audit log (PAI-SEC-014): the security audit log, newest first. Who did what to what, with filters by kind,
// outcome and text, paging and a JSON export. Read-only. The note under the table says where the log is kept
// (the database for security.audit.retention_days, or memory only when persistence is off).
import { h, patchInto } from '../dom.js';
import { btn, statusChip, errorState, emptyState, callout, pageHead, infoDialog, skeletonRows, toast } from '../ui.js';
import { api } from '../api.js';
import { fmtDayTime } from '../quiet_views_model.js';
import { isQuiet } from '../look.js';
import {
  SEGMENTS, PAGE_SIZE, auditParams, segmentLabel, actorText, targetText, outcomeChip, rangeText, memoryNote, detailRows, exportName,
} from '../audit_model.js';

export async function mount(container) {
  const quiet = isQuiet();
  let state = { category: null, outcome: '', q: '', routine: false, offset: 0, limit: PAGE_SIZE };
  let page = null; let error = null; let loading = true; let alive = true; let seq = 0;

  const segs = h('div', { class: 'au-segs', role: 'group', 'aria-label': 'Kind' });
  const search = h('input', { class: 'input au-search', type: 'search', placeholder: 'Search actions, targets, reasons', 'aria-label': 'Search the audit log' });
  const outcome = h('select', { class: 'select au-outcome', 'aria-label': 'Outcome' },
    h('option', { value: '' }, 'Any outcome'), h('option', { value: 'denied' }, 'Denied'), h('option', { value: 'allowed' }, 'Allowed'));
  const routineBox = h('input', { type: 'checkbox', id: 'au-routine' });
  const routine = h('label', { class: 'au-routine', for: 'au-routine' }, routineBox, 'Show routine checks');
  const exportBtn = btn('Export', { ic: quiet ? '' : 'code', size: 'sm', title: 'Download the rows that match as JSON' });
  exportBtn.id = 'audit-export';
  const note = h('div', { class: 'au-note', id: 'audit-memory-note' });
  const body = h('div', { class: 'card fit-card au-card' });
  const foot = h('div', { class: 'au-foot' });

  container.append(h('div', { class: 'page fit au-page', id: 'audit-page' },
    pageHead('Audit log', 'Every change made from the admin panel and every security decision, newest first.', ...(quiet ? [] : [exportBtn])),
    h('div', { class: 'au-bar' }, segs, h('div', { class: 'au-tools' }, search, outcome, routine)),
    body, foot, note));

  // Quiet: Export sits in the top bar as on the board (like Settings' actions); HUD keeps it in the page head.
  const topActions = quiet ? h('div', { class: 'topbar-actions', id: 'audit-actions' }, exportBtn) : null;
  if (topActions) document.querySelector('.topbar .q-live')?.before(topActions);
  if (topActions && !topActions.isConnected) container.querySelector('.page-head')?.append(topActions);

  let timer = null;
  search.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(() => { state = { ...state, q: search.value, offset: 0 }; load(); }, 250); });
  outcome.addEventListener('change', () => { state = { ...state, outcome: outcome.value, offset: 0 }; load(); });
  routineBox.addEventListener('change', () => { state = { ...state, routine: routineBox.checked, offset: 0 }; load(); });
  exportBtn.addEventListener('click', () => exportRows());

  async function load() {
    const mine = ++seq; loading = true; render();
    try { const p = await api('GET', '/admin/audit', { params: auditParams(state) }); if (mine === seq) { page = p; error = null; } }
    catch (e) { if (mine === seq) error = e; }
    if (mine === seq && alive) { loading = false; render(); }
  }

  async function exportRows() {
    try {
      const res = await api('GET', '/admin/audit/export', { params: auditParams(state, { page: false }), raw: true });
      const url = URL.createObjectURL(await res.blob());
      const a = h('a', { href: url, download: exportName(state) }); document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) { toast(e.message || 'Export failed', 'error'); }
  }

  function openRow(row) {
    infoDialog({ title: `${row.action}${row.target ? ` · ${row.target}` : ''}`, wide: false,
      body: h('dl', { class: 'kv rows au-detail' }, detailRows(row).map(([k, v]) => [h('dt', {}, k), h('dd', {}, v)]).flat()) });
  }

  function renderSegments() {
    patchInto(segs, (el) => {
      el.replaceChildren(...SEGMENTS.map((s) => h('button', {
        type: 'button', class: quiet ? 'au-seg' : 'btn sm', 'data-cat': s.id || 'all', 'aria-pressed': String(state.category === s.id),
        onclick: () => { state = { ...state, category: s.id, offset: 0 }; load(); },
      }, segmentLabel(s, page?.counts))));
    });
  }

  function row(r) {
    const chip = outcomeChip(r);
    return h('tr', { class: 'au-row', tabindex: '0', 'data-id': r.id, onclick: () => openRow(r), onkeydown: (e) => { if (e.key === 'Enter') openRow(r); } },
      h('td', { class: 'au-when' }, fmtDayTime(r.at)),
      h('td', { class: 'au-who' }, actorText(r)),
      h('td', { class: 'au-action' }, h('strong', {}, r.action), chip ? [' ', statusChip(chip.status, chip.label)] : null),
      h('td', { class: 'au-target' }, targetText(r)));
  }

  function render() {
    if (!alive) return;
    renderSegments();
    patchInto(body, (el) => {
      if (loading && !page) { el.replaceChildren(skeletonRows(6, 4)); return; }
      if (error) { el.replaceChildren(errorState(error, load)); return; }
      if (!page?.rows?.length) {
        el.replaceChildren(emptyState('Nothing recorded yet', state.q || state.category || state.outcome
          ? 'No event matches these filters.' : 'Changes and security decisions appear here as they happen.', 'clipboard'));
        return;
      }
      el.replaceChildren(h('div', { class: 'table-wrap fit-scroll' }, h('table', { class: 'data au-table', id: 'audit-table' },
        h('thead', {}, h('tr', {}, ['When', 'Who', 'Action', 'Target'].map((c) => h('th', { scope: 'col' }, c)))),
        h('tbody', {}, page.rows.map(row)))));
    });
    patchInto(foot, (el) => {
      if (!page?.matched) { el.replaceChildren(); return; }
      const prev = btn('Newer', { size: 'sm', disabled: state.offset === 0, onclick: () => { state = { ...state, offset: Math.max(0, state.offset - state.limit) }; load(); } });
      const next = btn('Older', { size: 'sm', disabled: state.offset + state.limit >= page.matched, onclick: () => { state = { ...state, offset: state.offset + state.limit }; load(); } });
      el.replaceChildren(h('span', { class: 'au-range' }, rangeText(page)), h('div', { class: 'au-pager' }, prev, next));
    });
    note.replaceChildren(quiet ? memoryNote(page, fmtDayTime) : callout('info', memoryNote(page, fmtDayTime)));
  }

  load();
  return { unmount() { alive = false; clearTimeout(timer); topActions?.remove(); } };
}
