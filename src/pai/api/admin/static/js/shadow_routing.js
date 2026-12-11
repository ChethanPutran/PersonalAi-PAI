// Pure helpers for the "Routing (shadow)" card on the Devices tab: turn GET /system/routing/shadow into the figures and
// rows the card shows. No DOM, so it is unit-tested. Design: design_docs/01_orchestration/resource_aware_routing.md.

const pct = (v) => (v == null ? '—' : `${v}%`);

/** Headline figures. `hint` is the plain meaning, shown as a tooltip. */
export function kpis(s) {
  const scored = s.scored || 0;
  const failed = (s.outcomes || {}).failed ?? 0;
  const agree = s.agreement_pct;
  return [
    { label: 'Decisions seen', value: String(s.decisions ?? 0), hint: 'Every device choice since the backend started.', tone: '' },
    { label: 'Free choice', value: pct(s.free_choice_pct), hint: 'Share of decisions where two or more devices could run it and none was pinned. If this is low, resource routing has little to decide.', tone: '' },
    { label: 'Scorer agrees', value: pct(s.agreement_pct), hint: 'How often the resource scorer would have picked the same device as the router.', tone: agree == null ? '' : agree >= 80 ? 'ok' : agree < 50 ? 'warn' : '' },
    { label: 'Stressed choices', value: String(s.stressed_choice ?? 0), hint: 'The router picked a device that was busy, hot or low on battery while a clearly better one was available.', tone: (s.stressed_choice ?? 0) > 0 ? 'warn' : '' },
    { label: 'Missing data', value: scored ? `${s.some_no_data ?? 0} of ${scored}` : '—', hint: 'Decisions where at least one candidate had no recent figures.', tone: scored && (s.some_no_data ?? 0) / scored > 0.25 ? 'warn' : '' },
    { label: 'Failed tasks', value: `${(s.outcomes || {}).failed ?? 0} of ${(s.outcomes || {}).recorded ?? 0}`, hint: 'Outcomes recorded for scored decisions.', tone: failed > 0 ? 'warn' : '' },
  ];
}

/** Short readable name for a device id, using the device list when it knows it. */
export function deviceName(id, devices) {
  const d = (devices || []).find((x) => x.id === id);
  return d && d.name ? d.name : String(id || '').slice(0, 8);
}

/** Rows for the recent-decisions table, newest first (the endpoint already orders them). */
export function recentRows(s, devices, limit = 10) {
  return (s.recent || []).slice(0, limit).map((r) => {
    const o = r.outcome;
    const worst = (r.candidates || []).find((c) => c.device_id === r.router_pick);
    const penalties = worst ? worst.reasons.filter((x) => x.points < 0).map((x) => x.tag) : [];
    return {
      at: r.at ? new Date(r.at * 1000).toISOString() : null,
      capability: r.capability,
      router: deviceName(r.router_pick, devices),
      scorer: deviceName(r.shadow_pick, devices),
      agrees: !!r.agrees,
      stressed: !!r.stressed_choice,
      outcome: o ? (o.ok ? 'ok' : `failed${o.error ? `: ${o.error}` : ''}`) : '—',
      penalties,
    };
  });
}

/** "cpu_high ×12, memory_low ×3" for the penalties the router's picks carried. */
export function penaltyText(s) {
  const p = s.penalties_on_router_pick || {};
  const parts = Object.entries(p).sort((a, b) => b[1] - a[1]).map(([k, v]) => `${k.replace(/_/g, ' ')} ×${v}`);
  return parts.length ? parts.join(', ') : 'none';
}

/** Penalties on the router's picks as chips, most frequent first: [{ label: 'cpu high', count: 12 }]. */
export function penaltyChips(s) {
  return Object.entries(s.penalties_on_router_pick || {}).sort((a, b) => b[1] - a[1]).map(([k, v]) => ({ label: k.replace(/_/g, ' '), count: v }));
}

/** Chip kind for the "Same?" column: a stressed difference is the one to look at. */
export const sameKind = (row) => (row.agrees ? 'completed' : row.stressed ? 'paused' : 'pending');

/** Chip kind for an outcome text from recentRows. */
export const outcomeKind = (text) => (text === 'ok' ? 'completed' : String(text).startsWith('failed') ? 'failed' : 'pending');
