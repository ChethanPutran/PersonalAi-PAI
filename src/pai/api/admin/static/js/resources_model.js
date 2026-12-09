// Pure helpers for the Resources page (no DOM): readable labels and values for the server's resource figures.

const LABELS = {
  rss_bytes: 'Resident memory', vms_bytes: 'Virtual memory', cpu_seconds: 'CPU time', open_fds: 'Open file descriptors',
  asyncio_tasks: 'Asyncio tasks', gc_counts: 'GC pending (gen 0/1/2)', gc_objects: 'Tracked Python objects',
};

export function labelFor(key) {
  if (LABELS[key]) return LABELS[key];
  const words = String(key).replace(/_/g, ' ').trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export function fmtBytes(n) {
  if (!Number.isFinite(n)) return '—';
  const units = ['B', 'KB', 'MB', 'GB', 'TB']; let i = 0; let v = n;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${v >= 100 || i === 0 ? v.toFixed(0) : v.toFixed(1)} ${units[i]}`;
}

export function fmtValue(key, v) {
  if (v === null || v === undefined) return '—';
  if (Array.isArray(v)) return v.join(' / ');
  if (typeof v === 'number') {
    if (key.endsWith('_bytes')) return fmtBytes(v);
    if (key.endsWith('_seconds')) return `${v.toFixed(1)} s`;
    return Number.isInteger(v) ? v.toLocaleString('en-US') : v.toFixed(2);
  }
  return typeof v === 'object' ? Object.entries(v).map(([k, x]) => `${k}: ${x}`).join(', ') : String(v);
}

/** `{process:{...}, runtime:{...}, collections:{...}}` -> [{title, rows:[[label, text]]}], skipping the timestamp and empty groups. */
export function resourceGroups(resources) {
  const out = [];
  for (const [group, vals] of Object.entries(resources || {})) {
    if (!vals || typeof vals !== 'object' || Array.isArray(vals)) continue;
    const rows = Object.entries(vals).filter(([, v]) => v !== null && v !== undefined).map(([k, v]) => [labelFor(k), fmtValue(k, v)]);
    if (rows.length) out.push({ title: labelFor(group), rows });
  }
  return out;
}
