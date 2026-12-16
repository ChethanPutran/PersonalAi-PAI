// Pure helpers (no DOM) for provider readiness, auto order and probes (PAI-BIP-010): the Settings badges, the ordered
// `auto_order` editor and the Resources "Providers" card read GET /admin/providers through these.

const STATE_CHIP = {
  ready: ['completed', 'ready'],
  missing_key: ['failed', 'needs key'],
  missing_url: ['failed', 'needs URL'],
  invalid_url: ['failed', 'bad URL'],
  unsupported: ['neutral', 'cannot do it'],
  cooling_down: ['paused', 'cooling down'],
  quota_exhausted: ['paused', 'allowance used up'],
};

/** {cls, label, title} for a readiness row: the chip class, a short label and the safe detail as the tooltip. */
export function readinessChip(row) {
  if (!row) return { cls: 'neutral', label: 'unknown', title: 'Readiness not available' };
  const [cls, label] = STATE_CHIP[row.state] || ['neutral', String(row.state || 'unknown')];
  const why = [row.detail, row.env_var && row.state === 'missing_key' ? `set ${row.env_var} in .env` : ''].filter(Boolean);
  return { cls, label, title: [...new Set(why)].join(' · ') };
}

/** provider name -> readiness row for one family (empty when the view or the family is missing). */
export function readinessByProvider(view, family) {
  const fam = (view?.families || []).find((f) => f.family === family);
  return Object.fromEntries((fam?.providers || []).map((p) => [p.provider, p]));
}

/** A copy of `list` with item `index` moved by `delta` (-1 up, +1 down); out-of-range moves change nothing. */
export function moveItem(list, index, delta) {
  const out = [...list];
  const to = index + delta;
  if (index < 0 || index >= out.length || to < 0 || to >= out.length) return out;
  [out[index], out[to]] = [out[to], out[index]];
  return out;
}

/** Add `name` at the end (on) or remove it (off); the order of the others is kept. */
export function toggleOrdered(list, name, on) {
  const rest = list.filter((x) => x !== name);
  return on ? [...rest, name] : rest;
}

/** "ok in 120 ms, 12:01:05" / "failed (rate_limited): message, 12:01:05" for a probe result, or '' when none. */
export function probeSummary(probe) {
  if (!probe) return '';
  const at = probe.at ? new Date(probe.at).toLocaleTimeString() : '';
  const head = probe.ok ? `ok in ${probe.latency_ms} ms` : `failed${probe.failure ? ` (${probe.failure})` : ''}: ${probe.message}`;
  return at ? `${head}, ${at}` : head;
}

/** Text for a family's mode: "auto: google → osm", "auto (weighted): tavily → serper" or "named: osm". */
export function modeText(fam) {
  if (!fam) return '';
  if (fam.mode !== 'auto') return `named: ${fam.active}`;
  const how = fam.strategy === 'weighted' ? ' (weighted)' : '';
  return `auto${how}: ${(fam.order || []).join(' → ')}`;
}

/** "used 12 / 1000 this month, renews 2027-01-01" for a metered provider's allowance, or '' when it has none. */
export function quotaText(quota) {
  if (!quota) return '';
  const per = { day: ' today', month: ' this month', once: ' (one-time credits)' }[quota.period] || '';
  const reserve = quota.reserve ? `, ${quota.reserve} kept in reserve` : '';
  const when = quota.resets_at ? `, renews ${String(quota.resets_at).slice(0, 10)}`
    : quota.expires ? `, lapse after ${quota.expires}` : '';
  return `used ${quota.used} / ${quota.limit}${per}${reserve}${when}`;
}

/** Rows for the Resources Providers card: the providers in use first (in order), then the others. */
export function providerRows(fam) {
  const order = fam?.order || [];
  const rank = (p) => (order.includes(p.provider) ? order.indexOf(p.provider) : order.length);
  return [...(fam?.providers || [])].sort((a, b) => rank(a) - rank(b)).map((p) => ({
    provider: p.provider,
    inUse: Boolean(p.in_use),
    chip: readinessChip(p),
    circuit: p.circuit && p.circuit !== 'closed' ? p.circuit.replace('_', '-') : '',
    lastFailure: p.last_failure || '',
    quota: quotaText(p.quota),
    probe: probeSummary(p.last_probe),
    operations: (p.operations || []).join(', '),
  }));
}
