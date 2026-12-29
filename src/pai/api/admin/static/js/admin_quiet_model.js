// Pure helpers for the quiet look of the admin Devices, Users and Usage pages (PAI-FE-011 phase 8, fork A2): what the
// boards show as bars, chips and tiles, computed from the API's own fields. No DOM here, so it is unit-tested.
import { fmtBytes, fmtPct } from './device_resources.js';

/** The tile (icon + colour) for a device row, from its reported type. */
export function deviceTile(type) {
  switch (String(type || '').toLowerCase()) {
    case 'phone': case 'tablet': return { ic: 'devices', tone: 'green' };
    case 'server': return { ic: 'database', tone: 'gray' };
    case 'laptop': return { ic: 'devices', tone: 'violet' };
    case 'desktop': return { ic: 'devices', tone: 'blue' };
    default: return { ic: 'devices', tone: 'gray' };
  }
}

const SWITCHES = [['remote_install', 'Remote install'], ['remote_invoke', 'Remote invoke'], ['log_streaming', 'Log streaming'],
  ['resource_reporting', 'Resource sharing'], ['terminal', 'Terminal']];

/** The owner's switches as chips: [{label, on}] in a fixed order (a missing switch counts as off). */
export function switchChips(switches) {
  const s = switches || {};
  return SWITCHES.map(([key, label]) => ({ label: `${label}: ${s[key] ? 'on' : 'off'}`, on: Boolean(s[key]) }));
}

/** A bar's colour: red at 90 % and over, orange at 75 %, else the accent. */
// Board AdminDevices: accent up to 70 %, orange above, red above 85 %.
export const barTone = (pct) => (pct == null ? 'none' : pct > 85 ? 'danger' : pct > 70 ? 'warn' : 'ok');

/** CPU, memory and disk of a device's latest report as bars: [{label, pct, text, tone}]; a missing figure is left out. */
export function resourceBars(latest) {
  if (!latest) return [];
  const out = [];
  const cpu = latest.cpu || {};
  if (cpu.percent != null) {
    const load = cpu.load1 != null ? ` · load ${Math.round(cpu.load1 * 10) / 10}` : '';
    out.push({ label: 'CPU', pct: cpu.percent, text: `${fmtPct(cpu.percent)}${load}${cpu.cores ? ` · ${cpu.cores} cores` : ''}`, tone: barTone(cpu.percent) });
  }
  const mem = latest.memory || {};
  if (mem.total) out.push({ label: 'Memory', pct: mem.used_pct, text: `${fmtPct(mem.used_pct)} of ${fmtBytes(mem.total)} (${fmtBytes(mem.available)} free)`, tone: barTone(mem.used_pct) });
  const disk = latest.disk || {};
  if (disk.total) out.push({ label: 'Disk', pct: disk.used_pct, text: `${fmtPct(disk.used_pct)} of ${fmtBytes(disk.total)} (${fmtBytes(disk.free)} free)`, tone: barTone(disk.used_pct) });
  (latest.gpus || []).forEach((g, i, all) => {
    if (g.util == null) return;
    const memory = g.mem_total ? ` · ${fmtBytes(g.mem_used)} of ${fmtBytes(g.mem_total)}` : '';
    out.push({ label: all.length > 1 ? `GPU ${i + 1}` : 'GPU', pct: g.util, text: `${fmtPct(g.util)}${memory}${g.name ? ` · ${g.name}` : ''}`, tone: barTone(g.util) });
  });
  const battery = latest.battery || {};
  if (battery.percent != null) {
    // A battery is bad when it is LOW, the other way round from the meters above.
    const low = battery.charging ? 'ok' : battery.percent <= 10 ? 'danger' : battery.percent <= 20 ? 'warn' : 'ok';
    out.push({ label: 'Battery', pct: battery.percent, text: `${fmtPct(battery.percent)}${battery.charging ? ' · charging' : ''}${battery.power_save ? ' · power saver on' : ''}`, tone: low });
  }
  return out;
}

/** "5 / 8" for a user's plugins. */
export const pluginCount = (u) => `${u?.plugins_enabled ?? 0} / ${u?.plugins_total ?? 0}`;

/** An account's AI use this month as a bar (from GET /system/users/usage): {used, of, pct, tone}. */
export function usageBar(st, fmtCost) {
  if (!st) return null;
  const used = fmtCost(st.used_usd || 0);
  if (st.unlimited || st.limit_usd == null) return { used, of: 'no limit', pct: 0, tone: 'none' };
  const of = `of ${fmtCost(st.limit_usd)}${st.limit_source === 'default' ? ' (default)' : ''}`;
  const pct = st.percent ?? 0;
  return { used, of, pct, tone: st.exceeded ? 'danger' : pct >= 75 ? 'warn' : 'ok' };
}

/** A managed cloud server's line in the Users table: {state, chipKind, hours, pct}. No server = state "none". */
export function serverLine(server) {
  if (!server) return { state: 'none', chipKind: 'neutral', hours: '—', pct: 0 };
  const u = server.usage || {};
  const limit = u.limit_hours;
  const state = `${server.status}${u.exceeded ? ' · limit' : ''}`;
  const chipKind = u.exceeded ? 'error' : server.status === 'running' ? 'online' : server.status === 'error' ? 'error' : 'neutral';
  const used = Math.round((u.used_hours || 0) * 10) / 10;
  return { state, chipKind, hours: limit != null ? `${used} of ${limit} h` : `${used} h`, pct: limit ? Math.min(100, (100 * (u.used_hours || 0)) / limit) : 0 };
}

/** "Small (2 CPU, 4 GB)" from a server's preset and its resources. */
export function serverSize(server) {
  if (!server) return '';
  const r = server.resources || {};
  const name = server.preset ? server.preset[0].toUpperCase() + server.preset.slice(1) : 'Custom';
  const parts = [r.cpus != null ? `${r.cpus} CPU` : null, r.memory_mb ? `${Math.round(r.memory_mb / 1024)} GB` : null].filter(Boolean);
  return parts.length ? `${name} (${parts.join(', ')})` : name;
}

/** Parse the limit typed into a field: '' = clear (null), a number >= 0 = that value, anything else = undefined (refuse). */
export function parseLimit(text) {
  const t = String(text ?? '').trim();
  if (t === '') return null;
  const v = Number(t);
  return Number.isFinite(v) && v >= 0 ? v : undefined;
}

const TONES = ['violet', 'teal', 'orange', 'green', 'red', 'blue'];
/** A stable avatar colour for an account (same id, same colour). */
export function avatarTone(id) {
  let n = 0;
  for (const ch of String(id || '')) n = (n * 31 + ch.charCodeAt(0)) >>> 0;
  return TONES[n % TONES.length];
}

/** Two letters for an avatar: the display name's initials, else the e-mail's ("priya.n@" -> "PN", "alex@" -> "AL"). */
export function userInitials(u) {
  const name = String(u?.display_name || '').trim();
  if (name) {
    const w = name.split(/\s+/);
    return (w.length > 1 ? w[0][0] + w[w.length - 1][0] : name.slice(0, 2)).toUpperCase();
  }
  const local = String(u?.email || u?.id || '?').split('@')[0];
  const w = local.split(/[._-]+/).filter(Boolean);
  return (w.length > 1 ? w[0][0] + w[1][0] : local.slice(0, 2)).toUpperCase();
}

/** A held file's tile colour from its media type (the Artifacts board): images green/orange, tables green, text blue/violet. */
export function fileTone(mediaType) {
  const t = String(mediaType || '').toLowerCase();
  if (t === 'image/png') return 'orange';
  if (t.startsWith('image/')) return 'teal';
  if (t.includes('csv') || t.includes('spreadsheet')) return 'green';
  if (t === 'text/plain') return 'violet';
  if (t.startsWith('text/') || t.includes('json') || t.includes('markdown')) return 'blue';
  return 'gray';
}

/** True when a held file expires within five minutes (shown in orange). */
export const expiresSoon = (seconds) => seconds != null && seconds < 300;
