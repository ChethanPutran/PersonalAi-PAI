// Code Review tab: the pure helpers (PAI-OBS-008). No DOM, so node can test them.

/** Share of the review done, 0..100. Chunks reviewed or failed count as passed; with nothing planned yet it is 0. */
export function percent(p) {
  const total = Number(p?.chunks_total) || 0;
  if (!total) return 0;
  const passed = (Number(p.chunks_done) || 0) + (Number(p.chunks_failed) || 0);
  return Math.max(0, Math.min(100, Math.round((passed / total) * 100)));
}

/** "2h 05m", "7m", "40s", or '' when unknown. */
export function etaText(seconds) {
  if (seconds == null || !Number.isFinite(Number(seconds)) || seconds < 0) return '';
  const s = Math.round(Number(seconds));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m`;
  return `${Math.floor(m / 60)}h ${String(m % 60).padStart(2, '0')}m`;
}

export const ACTIVE_STATES = new Set(['running', 'stopping']);
export const isActive = (p) => ACTIVE_STATES.has(p?.state);

/** The chip class + label for a run state. */
export function stateChip(state) {
  const map = { running: ['running', 'running'], stopping: ['warn', 'stopping'], done: ['completed', 'done'], stopped: ['paused', 'stopped'], failed: ['failed', 'failed'], idle: ['queued', 'starting'] };
  const [cls, label] = map[state] || ['unknown', String(state || 'unknown')];
  return { cls, label };
}

/** What a person can do with a run in this state. */
export function actionsFor(run) {
  const st = run?.progress?.state;
  return { stop: !!run?.running && isActive(run.progress), resume: !run?.running && (st === 'stopped' || st === 'failed' || st === 'running' || st === 'stopping'),
    remove: !run?.running, report: !!run?.progress?.chunks_total };
}

/** One line under a run: what has been done so far. */
export function summaryLine(p) {
  if (!p) return '';
  const bits = [`${p.chunks_done ?? 0}/${p.chunks_total ?? 0} chunks`, `${p.files_total ?? 0} files`, `${p.findings ?? 0} findings`];
  if (p.verify_total) bits.push(`${p.verified ?? 0}/${p.verify_total} checked`);
  if (p.chunks_failed) bits.push(`${p.chunks_failed} failed`);
  if (p.dropped_unquoted) bits.push(`${p.dropped_unquoted} dropped (quote not in file)`);
  return bits.join(' · ');
}

/** The POST body from the form fields: empty fields are left out so the server's defaults apply. */
export function buildStartBody(f) {
  const body = {};
  for (const k of ['root', 'paths', 'include', 'exclude', 'rules', 'verify', 'categories', 'min_severity']) {
    const v = String(f?.[k] ?? '').trim();
    if (v) body[k] = v;
  }
  for (const k of ['workers', 'max_files']) { const n = parseInt(f?.[k], 10); if (Number.isFinite(n) && n > 0) body[k] = n; }
  const h = parseFloat(f?.max_hours); if (Number.isFinite(h) && h > 0) body.max_hours = h;
  return body;
}

/** Findings grouped by folder (first three path parts), most severe first inside each group. */
export function groupFindings(findings) {
  const rank = { high: 0, medium: 1, low: 2 };
  const groups = new Map();
  for (const f of findings || []) {
    const parts = String(f.path || '').split('/');
    const area = parts.length > 3 ? parts.slice(0, 3).join('/') : parts.slice(0, -1).join('/') || '.';
    if (!groups.has(area)) groups.set(area, []);
    groups.get(area).push(f);
  }
  return [...groups.entries()].sort(([a], [b]) => a.localeCompare(b))
    .map(([area, items]) => ({ area, items: items.sort((x, y) => (rank[x.severity] ?? 3) - (rank[y.severity] ?? 3) || x.line - y.line) }));
}

/** Text of one finding for pasting into an issue: plain, no markup from the model beyond what it wrote. */
export function findingText(f) {
  const lines = [`[${f.severity}/${f.category}] ${f.path}:${f.line} — ${f.claim}`];
  if (f.why) lines.push(`Why: ${f.why}`);
  if (f.quote) lines.push(`Code: ${f.quote}`);
  if (f.suggestion) lines.push(`Fix: ${f.suggestion}`);
  if (f.verdict && f.verdict !== 'pending') lines.push(`Check: ${f.verdict}${f.verdict_reason ? ` — ${f.verdict_reason}` : ''}${f.failing_input ? ` (input: ${f.failing_input})` : ''}`);
  return lines.join('\n');
}

export const VERDICT_LABEL = { yes: 'confirmed', no: 'rejected', unsure: 'unsure', pending: 'not checked', skipped: 'skipped' };
