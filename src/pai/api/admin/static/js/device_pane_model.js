// Pure helpers for the admin Devices page (board AdminDevices: the selected device beside the list; board AdminDeviceDetail:
// the device's own page) and its live figures (PAI-DEV-021 live view). No DOM here, so it is unit-tested
// (tests/admin/js/device_pane_model.test.mjs).

import { fmtBytes, fmtPct } from './device_resources.js';

/** Which device the page shows: the one in the link, else the one already shown, else the first CONNECTED one, else the
 *  first online one, else the first. `null` when there is none. */
export function pickDevice(devices, { param = null, selected = null } = {}) {
  if (!devices || !devices.length) return null;
  const has = (id) => id && devices.some((d) => d.id === id);
  if (has(param)) return param;
  if (has(selected)) return selected;
  return (devices.find((d) => d.connected) || devices.find((d) => d.status === 'online') || devices[0]).id;
}

/** A stored time without a zone is UTC (SQLite hands datetimes back naive): say so, or the browser reads it as local. */
export function utcIso(iso) {
  if (!iso || typeof iso !== 'string') return iso;
  return /(Z|[+-]\d\d:?\d\d)$/.test(iso) ? iso : `${iso}Z`;
}

/** Bits per second, as the board writes them: "3.1 Mbit/s", "420 kbit/s". `bytesPerSec` is what devices report. */
export function fmtBits(bytesPerSec) {
  if (bytesPerSec == null || Number.isNaN(Number(bytesPerSec))) return '—';
  let v = Number(bytesPerSec) * 8;
  const u = ['bit/s', 'kbit/s', 'Mbit/s', 'Gbit/s'];
  let i = 0;
  while (v >= 1000 && i < u.length - 1) { v /= 1000; i += 1; }
  return `${v >= 100 || i === 0 ? Math.round(v) : Math.round(v * 10) / 10} ${u[i]}`;
}

/** The line under the meters: network, latency, battery and PAI's own use; a stale report says so instead. */
export function netLine(latest, fmtWhen = (iso) => iso) {
  if (!latest) return '';
  if (latest.stale) return `Reported ${fmtWhen(latest.received_at)} (stale: no recent heartbeat with figures)`;
  const n = latest.network || {};
  const parts = [];
  if (n.kind) {
    parts.push(`${n.kind}${n.metered ? ' (metered)' : ''}`);
    if (n.rx_bps != null) parts.push(`down ${fmtBits(n.rx_bps)}`);
    if (n.tx_bps != null) parts.push(`up ${fmtBits(n.tx_bps)}`);
    if (n.rtt_ms != null) parts.push(`${Math.round(n.rtt_ms)} ms to PAI`);
  }
  const out = [parts.join(' · ')];
  const b = latest.battery;
  if (b && b.percent != null) out.push(`Battery ${fmtPct(b.percent)}${b.charging ? ', charging' : ''}${b.power_save ? ', power saver on' : ''}`);
  const p = latest.pai || {};
  const pai = [];
  if (p.cpu_percent != null) pai.push(`CPU ${fmtPct(p.cpu_percent)}`);
  if (p.rss != null) pai.push(`memory ${fmtBytes(p.rss)}`);
  if (p.tasks_running != null) pai.push(`${p.tasks_running} task${p.tasks_running === 1 ? '' : 's'} running`);
  if (pai.length) out.push(`PAI itself: ${pai.join(' · ')}`);
  return out.filter(Boolean).join('. ');
}

/** GPUs and temperature, one short line each (the board's meters cover CPU, memory and disk). */
export function extraLines(latest) {
  if (!latest) return [];
  const out = (latest.gpus || []).map((g, i) => `GPU ${i + 1}: ${g.name || 'GPU'} · ${fmtPct(g.util)}${g.mem_total ? ` · ${fmtBytes(g.mem_used)} of ${fmtBytes(g.mem_total)}` : ''}`);
  if (latest.thermal && latest.thermal !== 'none') out.push(`Thermal: ${latest.thermal}`);
  return out;
}

/** The board's small bar chart: `n` equal time slots from `since` to `until`, each the mean of the stored points in it
 *  (`key`, default CPU average). A slot with no data is `value: null` (drawn empty, never as 0). Heights are % of 100. */
export function sparkSlots(points, { since, until, n = 24, key = 'cpu_avg' } = {}) {
  const t0 = Date.parse(since), t1 = Date.parse(until);
  if (!(t1 > t0)) return [];
  const step = (t1 - t0) / n;
  const sums = Array.from({ length: n }, () => ({ s: 0, c: 0 }));
  for (const p of points || []) {
    const v = p[key];
    if (v == null) continue;
    const i = Math.floor((Date.parse(p.bucket_start) - t0) / step);
    if (i < 0 || i >= n) continue;
    sums[i].s += v; sums[i].c += 1;
  }
  return sums.map((x, i) => {
    const value = x.c ? x.s / x.c : null;
    return { value, pct: value == null ? 0 : Math.max(2, Math.min(100, value)), start: new Date(t0 + i * step).toISOString() };
  });
}

const RANGE_WORDS = { '1h': '1 h', '24h': '24 h', '7d': '7 days', '10d': '10 days' };
/** "CPU, 24 h ago" for the caption under the bars. */
export const sparkCaption = (range) => `CPU, ${RANGE_WORDS[range] || range} ago`;

/** The three figures of the History card (board: Uptime, Connections, Longest offline). */
export function uptimeFigures(summary, duration) {
  if (!summary) return [];
  return [
    ['Uptime', summary.uptime_pct == null ? '—' : `${summary.uptime_pct}%`],
    ['Connections', String(summary.connections ?? 0)],
    ['Longest offline', duration(summary.longest_offline_seconds || 0)],
  ];
}

/** Duration the way the board writes it: "19 min", "1 h 50 min", "12 h 4 min", "3 days". */
export function shortDuration(sec) {
  const s = Math.max(0, Math.round(sec || 0));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min`;
  const hrs = Math.floor(m / 60);
  if (hrs < 48) return m % 60 ? `${hrs} h ${m % 60} min` : `${hrs} h`;
  return `${Math.floor(hrs / 24)} days`;
}

// One stored bucket's figures taken from one live sample (same names as the server's buckets, devices/resources.py).
function sampleFigures(s) {
  const gpu = (s.gpus || []).map((g) => g.util).filter((v) => v != null);
  return {
    cpu_avg: s.cpu?.percent ?? null, cpu_max: s.cpu?.percent ?? null,
    mem_used_pct_avg: s.memory?.used_pct ?? null, mem_used_pct_max: s.memory?.used_pct ?? null,
    disk_used_pct: s.disk?.used_pct ?? null,
    gpu_util_avg: gpu.length ? Math.max(...gpu) : null, gpu_util_max: gpu.length ? Math.max(...gpu) : null,
    net_rx_bps_avg: s.network?.rx_bps ?? null, net_tx_bps_avg: s.network?.tx_bps ?? null, rtt_ms_avg: s.network?.rtt_ms ?? null,
    battery_min: s.battery?.percent ?? null, battery_last: s.battery?.percent ?? null, charging: s.battery?.charging ?? null,
    pai_cpu_avg: s.pai?.cpu_percent ?? null, pai_rss_max: s.pai?.rss ?? null, tasks_running_max: s.pai?.tasks_running ?? null,
  };
}
const AVG_KEYS = ['cpu_avg', 'mem_used_pct_avg', 'gpu_util_avg', 'net_rx_bps_avg', 'net_tx_bps_avg', 'rtt_ms_avg', 'pai_cpu_avg'];
const MAX_KEYS = ['cpu_max', 'mem_used_pct_max', 'gpu_util_max', 'pai_rss_max', 'tasks_running_max'];

/** Put a live sample into the stored points WITHOUT refetching: into the newest bucket when it falls in it (weighted the
 *  way the server averages its open bucket), else as a new bucket. Same sample twice (same `received_at`) changes
 *  nothing; an older one is ignored. Returns a new array; the stored 5-minute buckets keep their meaning. */
export function appendLivePoint(points, sample, bucketSeconds = 300) {
  if (!sample || !sample.received_at) return points;
  const pts = points || [];
  const t = Date.parse(sample.received_at);
  const size = Math.max(1, bucketSeconds) * 1000;
  const start = new Date(t - (t % size)).toISOString();
  const last = pts[pts.length - 1];
  if (last && last.live_at && Date.parse(last.live_at) >= t) return pts;
  const fig = sampleFigures(sample);
  if (last && Date.parse(last.bucket_start) === Date.parse(start)) {
    const n = last.samples || 0;
    const row = { ...last, samples: n + 1, live_at: sample.received_at };
    for (const k of AVG_KEYS) row[k] = fig[k] == null ? last[k] : last[k] == null ? fig[k] : (last[k] * n + fig[k]) / (n + 1);
    for (const k of MAX_KEYS) row[k] = fig[k] == null ? last[k] : last[k] == null ? fig[k] : Math.max(last[k], fig[k]);
    if (fig.battery_min != null) row.battery_min = last.battery_min == null ? fig.battery_min : Math.min(last.battery_min, fig.battery_min);
    for (const k of ['battery_last', 'charging', 'disk_used_pct']) if (fig[k] != null) row[k] = fig[k];
    return [...pts.slice(0, -1), row];
  }
  if (last && Date.parse(last.bucket_start) > Date.parse(start)) return pts;
  return [...pts, { bucket_start: start, samples: 1, live_at: sample.received_at, ...fig }];
}

/** "Live · updated 12:04:31" / "Paused" / "Waiting for the next heartbeat" for the small indicator. */
export function liveLabel(state, lastAt, fmtTime) {
  if (state === 'paused') return 'Paused';
  if (state === 'off') return 'Not shared';
  return lastAt ? `Live · updated ${fmtTime(lastAt)}` : 'Live · waiting for a heartbeat';
}
