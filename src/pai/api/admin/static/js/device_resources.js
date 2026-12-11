// Pure helpers for the device "Resources" section: shrink up to ~3000 stored buckets to a drawable number of points
// (average of averages, max of maxima) and turn them into chart series. No DOM here, so it is unit-tested.

const AVG = ['cpu_avg', 'mem_used_pct_avg', 'gpu_util_avg', 'net_rx_bps_avg', 'net_tx_bps_avg', 'rtt_ms_avg', 'pai_cpu_avg'];
const MAX = ['cpu_max', 'mem_used_pct_max', 'gpu_util_max', 'gpu_mem_used_pct_max', 'pai_rss_max', 'tasks_running_max'];

const mean = (xs) => { const v = xs.filter((x) => x != null); return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null; };
const maxOf = (xs) => { const v = xs.filter((x) => x != null); return v.length ? Math.max(...v) : null; };
const minOf = (xs) => { const v = xs.filter((x) => x != null); return v.length ? Math.min(...v) : null; };

/** Group consecutive points so that at most `limit` remain. Each result keeps `bucket_start` of its group's first point. */
export function downsample(points, limit = 72) {
  if (points.length <= limit) return points;
  const size = Math.ceil(points.length / limit);
  const out = [];
  for (let i = 0; i < points.length; i += size) {
    const g = points.slice(i, i + size);
    const row = { bucket_start: g[0].bucket_start, samples: g.reduce((a, p) => a + (p.samples || 0), 0) };
    for (const k of AVG) row[k] = mean(g.map((p) => p[k]));
    for (const k of MAX) row[k] = maxOf(g.map((p) => p[k]));
    row.battery_min = minOf(g.map((p) => p.battery_min));
    row.battery_last = g[g.length - 1].battery_last;
    row.charging = g[g.length - 1].charging;
    out.push(row);
  }
  return out;
}

/** Keep only the points where at least one of `keys` has a value (a gap must not be drawn as 0). */
export function withValues(points, keys) { return points.filter((p) => keys.some((k) => p[k] != null)); }

export function fmtBytes(n) {
  if (n == null || Number.isNaN(Number(n))) return '—';
  const u = ['B', 'KB', 'MB', 'GB', 'TB']; let v = Number(n), i = 0;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i += 1; }
  return `${v >= 100 || i === 0 ? Math.round(v) : v.toFixed(1)} ${u[i]}`;
}

export const fmtRate = (bps) => (bps == null ? '—' : `${fmtBytes(bps)}/s`);
export const fmtPct = (v) => (v == null ? '—' : `${Math.round(v * 10) / 10}%`);

/** Chart definitions for the points; a chart with no data at all is left out. */
export function chartSpecs(points) {
  const specs = [
    { id: 'cpu', title: 'CPU, memory and GPU (%, average per bucket)', unit: '%', series: [
      { name: 'CPU', key: 'cpu_avg' }, { name: 'Memory', key: 'mem_used_pct_avg' }, { name: 'GPU', key: 'gpu_util_avg' }] },
    { id: 'pai', title: "PAI's own CPU (%, average per bucket)", unit: '%', series: [{ name: 'PAI', key: 'pai_cpu_avg' }] },
    { id: 'battery', title: 'Battery (% , lowest in bucket)', unit: '%', series: [{ name: 'Battery', key: 'battery_min' }] },
    { id: 'net', title: 'Network (KB/s, average per bucket)', unit: 'KB/s', scale: 1 / 1024, series: [
      { name: 'Down', key: 'net_rx_bps_avg' }, { name: 'Up', key: 'net_tx_bps_avg' }] },
  ];
  return specs.map((s) => {
    const keys = s.series.map((x) => x.key);
    const pts = withValues(points, keys);
    return { ...s, points: pts, series: s.series.filter((x) => pts.some((p) => p[x.key] != null)) };
  }).filter((s) => s.points.length && s.series.length);
}
