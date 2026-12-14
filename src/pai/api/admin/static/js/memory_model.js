// Memory inspector's pure helpers (dev tools only, PAI-MEM-010). No DOM here: the view calls these and tests run them in node.

export const LAYERS = [
  { id: 'short_term', label: 'Short-term', hint: 'working memory of recent turns (in RAM, expires)' },
  { id: 'episodic', label: 'Episodic', hint: 'the durable log of past interactions' },
  { id: 'semantic', label: 'Semantic', hint: 'vector index: what a question finds by meaning' },
  { id: 'long_term', label: 'Long-term', hint: 'preferences and profile facts learned from the user' },
  { id: 'procedural', label: 'Procedural', hint: 'capability sequences that worked for a goal' },
  { id: 'knowledge_graph', label: 'Knowledge graph', hint: 'facts as entities and relations (Neo4j)' },
];

export const layerLabel = (id) => LAYERS.find((l) => l.id === id)?.label || id;

/** "12 s ago", "5 min ago", "3 h ago", else the date. `ts` is unix seconds, an ISO string, or empty. */
export function when(ts, now = Date.now()) {
  if (ts === null || ts === undefined || ts === '') return '';
  const ms = typeof ts === 'number' ? ts * 1000 : Date.parse(ts);
  if (Number.isNaN(ms)) return String(ts);
  const s = Math.max(0, Math.round((now - ms) / 1000));
  if (s < 60) return `${s} s ago`;
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(ms).toISOString().slice(0, 16).replace('T', ' ');
}

/** "3 episodic · 2 semantic", zero layers left out; "nothing" when every layer was empty. */
export function countsLine(counts) {
  const parts = LAYERS.map((l) => [l.id, counts?.[l.id] || 0]).filter(([, n]) => n > 0).map(([id, n]) => `${n} ${layerLabel(id).toLowerCase()}`);
  return parts.length ? parts.join(' · ') : 'nothing';
}

/** What a layer card shows under its name. */
export function layerSummary(view) {
  if (!view.available) return view.note || 'unavailable';
  if (view.total === null || view.total === undefined) return 'available';
  return `${view.total} ${view.total === 1 ? 'row' : 'rows'}`;
}

/** Keep rows whose text, key or metadata mention every word of `query` (case-insensitive). Empty query keeps all. */
export function filterItems(items, query) {
  const words = String(query || '').toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return items;
  return items.filter((it) => {
    const hay = `${it.key || ''} ${it.text || ''} ${JSON.stringify(it.metadata || {})}`.toLowerCase();
    return words.every((w) => hay.includes(w));
  });
}

/** Trust chip class for a recalled item. */
export function trustKind(trust) {
  return trust === 'trusted' ? 'completed' : trust === 'quarantined' ? 'failed' : 'pending';
}

/** Every recalled item of a recall record as {layer, ...} rows, in the order the prompt reads them. */
export function recallRows(result) {
  const rows = [];
  for (const layer of ['long_term']) for (const p of result?.[layer] || []) rows.push({ layer, text: `${p.key}: ${p.value}`, trust: p.trust, importance: p.importance });
  for (const layer of ['semantic', 'episodic', 'short_term']) for (const m of result?.[layer] || []) rows.push({ layer, text: m.text, trust: m.trust, failed: m.failed, at: m.created_at });
  if (result?.procedural) rows.push({ layer: 'procedural', text: `${result.procedural.goal_pattern} → ${result.procedural.steps.join(' → ')} (success ${Math.round(result.procedural.success_rate * 100)}%)`, trust: 'trusted' });
  return rows;
}

/** One line on why recall_for_prompt left items out. */
export function filteredLine(f) {
  if (!f) return '';
  const parts = [['failed', f.failed], ['stale', f.stale], ['duplicate', f.duplicate]].filter(([, n]) => n > 0).map(([k, n]) => `${n} ${k}`);
  return parts.length ? `left out of the prompt: ${parts.join(', ')}` : '';
}
