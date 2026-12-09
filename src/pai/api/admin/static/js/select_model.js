// Pure logic behind the admin dropdown (no DOM): which option is next, what a typed prefix selects, where the list goes.
// `opts` is [{label, disabled}] in display order.

const usable = (o) => o && !o.disabled;

/** The enabled option after (dir=1) or before (dir=-1) `from`, not wrapping; `from` itself if there is none. */
export function step(opts, from, dir) {
  for (let i = from + dir; i >= 0 && i < opts.length; i += dir) if (usable(opts[i])) return i;
  return from;
}

/** First or last enabled option, or -1 when there is none. */
export function edge(opts, which) {
  const idx = opts.map((o, i) => (usable(o) ? i : -1)).filter((i) => i >= 0);
  return idx.length ? (which === 'first' ? idx[0] : idx[idx.length - 1]) : -1;
}

/** Move by `n` enabled options (PageUp/PageDown), stopping at the ends. */
export function jump(opts, from, dir, n = 5) {
  let i = from;
  for (let k = 0; k < n; k++) { const next = step(opts, i, dir); if (next === i) break; i = next; }
  return i;
}

/** Type-ahead: the enabled option whose label starts with `buffer`. A buffer of one repeated letter cycles through that letter's options. */
export function typeahead(opts, buffer, from) {
  const q = String(buffer || '').toLowerCase();
  if (!q) return -1;
  const cycle = q.length > 1 && [...q].every((c) => c === q[0]);
  const needle = cycle ? q[0] : q;
  const starts = (i) => usable(opts[i]) && String(opts[i].label).toLowerCase().startsWith(needle);
  const begin = cycle || q.length === 1 ? from + 1 : Math.max(from, 0);
  for (let k = 0; k < opts.length; k++) { const i = (begin + k) % opts.length; if (starts(i)) return i; }
  return -1;
}

/**
 * Where the list goes: below the control when it fits (or when there is more room below than above), else above.
 * rect = the control's box, viewport = {w, h}, popupH = the list's natural height.
 */
export function place({ rect, viewport, popupH, minW = 160, gap = 4, margin = 8, maxH = 320 }) {
  const below = viewport.h - rect.bottom - margin - gap;
  const above = rect.top - margin - gap;
  const up = popupH > below && above > below;
  const room = Math.max(120, up ? above : below);
  const maxHeight = Math.min(maxH, room);
  const height = Math.min(popupH, maxHeight);
  const width = Math.max(rect.width, minW);
  const left = Math.min(Math.max(margin, rect.left), Math.max(margin, viewport.w - width - margin));
  const top = up ? rect.top - gap - height : rect.bottom + gap;
  return { left: Math.round(left), top: Math.round(top), width: Math.round(width), maxHeight: Math.round(maxHeight), up };
}

/**
 * Suggestions for a typed query (combo box): items {value, label} whose value or label contains it, case-insensitively, in their
 * own order. An empty query keeps everything.
 */
export function filterItems(items, query) {
  const q = String(query || '').trim().toLowerCase();
  if (!q) return items.slice();
  return items.filter((i) => String(i.value).toLowerCase().includes(q) || String(i.label || '').toLowerCase().includes(q));
}
