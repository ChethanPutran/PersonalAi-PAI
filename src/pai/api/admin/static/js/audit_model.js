// Pure helpers of the Audit log screen (PAI-SEC-014): segments, request parameters, row text and the memory note.
// No DOM here, so node tests can cover it (tests/admin/js/audit_model.test.mjs).

/** The screen's segments, in order. `null` = All. The board shows the first five; Access and Runs show the rest of
 *  the security log (approvals, denials, terminals, executions) so nothing recorded is hidden. */
export const SEGMENTS = [
  { id: null, label: 'All' },
  { id: 'users', label: 'Users' },
  { id: 'devices', label: 'Devices' },
  { id: 'plugins', label: 'Plugins' },
  { id: 'settings', label: 'Settings' },
  { id: 'access', label: 'Access' },
  { id: 'runs', label: 'Runs' },
];

export const PAGE_SIZE = 50;

/** Query parameters for GET /admin/audit (and /export) from the screen state; empty filters are left out. */
export function auditParams(state, { page = true } = {}) {
  const p = {};
  if (state.category) p.category = state.category;
  if (state.outcome) p.outcome = state.outcome;
  if (state.q && state.q.trim()) p.q = state.q.trim();
  if (state.user) p.user = state.user;
  if (state.routine) p.routine = 'true';
  if (page) { p.limit = String(state.limit || PAGE_SIZE); p.offset = String(state.offset || 0); }
  return p;
}

/** Segment label with its count (counts come from the server under every filter but the category). */
export function segmentLabel(seg, counts = {}) {
  if (seg.id === null) {
    const total = Object.values(counts || {}).reduce((a, n) => a + (Number(n) || 0), 0);
    return total ? `All ${total}` : 'All';
  }
  const n = counts?.[seg.id];
  return n ? `${seg.label} ${n}` : seg.label;
}

/** Who did it: the e-mail when the account still exists, else the start of the id, else "System". */
export function actorText(row) {
  if (row?.actor) return row.actor;
  if (row?.actor_id) return String(row.actor_id).length > 12 ? `${String(row.actor_id).slice(0, 8)}…` : String(row.actor_id);
  return 'System';
}

/** The target column: what the action was done to, or an em dash. */
export const targetText = (row) => row?.target || '—';

/** Status chip for the outcome, or null when the event records no decision. */
export function outcomeChip(row) {
  if (row?.outcome === 'denied') return { status: 'failed', label: 'denied' };
  if (row?.outcome === 'allowed' && row?.category === 'access') return { status: 'completed', label: 'allowed' };
  return null;
}

/** "Showing 1–50 of 312" for the page under the table. */
export function rangeText(page) {
  if (!page || !page.matched) return '';
  const from = page.offset + 1;
  const to = Math.min(page.offset + page.rows.length, page.matched);
  return `Showing ${from}–${to} of ${page.matched}`;
}

/** The note that says where the log lives: in the database for `retention_days` days (the default), or, when the
 *  server keeps it in memory only (`security.audit.persist: false`), the newest `capacity` events until a restart. */
export function memoryNote(page, fmtWhen) {
  const kept = (page?.kept ?? 0).toLocaleString('en');
  const since = page?.oldest_at ? ` since ${fmtWhen(page.oldest_at)}` : '';
  if (page?.persisted) {
    const days = page.retention_days ?? 0;
    return `${kept} events${since}. Each event is kept for ${days} day${days === 1 ? '' : 's'}, then deleted.`;
  }
  const cap = (page?.capacity ?? 0).toLocaleString('en');
  return `Kept in the server's memory: ${kept} of at most ${cap} events${since}. `
    + 'A restart clears it, and the oldest events drop off when it is full.';
}

/** The detail lines of one row (label, value), skipping empty values; details last, in key order. */
export function detailRows(row) {
  const out = [];
  const add = (k, v) => { if (v !== null && v !== undefined && v !== '') out.push([k, String(v)]); };
  add('Type', row.type);
  add('Outcome', row.outcome !== 'none' ? row.outcome : '');
  add('Reason', row.reason);
  add('Who', row.actor ? `${row.actor} (${row.actor_id})` : row.actor_id);
  add('Target', row.target);
  add('Plugin', row.plugin_id);
  add('Capability', row.capability);
  add('Device', row.device_id);
  add('Task', row.task_id);
  for (const k of Object.keys(row.details || {}).sort()) add(k, row.details[k]);
  add('Event id', row.id);
  return out;
}

/** File name for an export, e.g. pai-audit-users-2026-12-17.json. */
export function exportName(state, now = new Date()) {
  const d = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
  return `pai-audit-${state.category || 'all'}-${d}.json`;
}
