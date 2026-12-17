// Tiny dependency-free SVG charts (bar, stacked bar, line). Every mark carries a <title> (hover tooltip and
// screen-reader text); the SVG has role="img" and an aria-label. Colours come from CSS classes (.ch-s0..s3).
// The quiet look (PAI-FE-011) draws the boards' charts instead (css/quiet_charts.css): bars as flex columns with no
// y axis on a single baseline, lines as thin polylines between three solid gridlines, three x labels at most. The
// HUD output below the quiet section is unchanged (tests/admin/js/charts.test.mjs compares it with a snapshot).
import { h, s } from './dom.js';
import { niceTicks } from './usage_data.js';
import { isQuiet } from './look.js';

/** Which x labels the quiet look prints: first, middle and last (the boards' three-label axis), no duplicates. */
export function edgeLabelIndices(n) {
  if (n <= 0) return [];
  return [...new Set([0, Math.floor((n - 1) / 2), n - 1])];
}

/** Quiet line box (board AdminResources): 400 x 120, gridlines at 20 / 60 / 100, values between 100 (low) and 20 (high). */
export const QUIET_LINE = Object.freeze({ width: 400, height: 120, top: 20, mid: 60, bottom: 100 });

/** Points of one quiet polyline. lo..hi maps onto the bottom..top gridline; slots places the values at the right
 *  end of a wider window (a filling live chart), default = exactly the values. */
export function quietLinePoints(values, { lo = 0, hi, slots = values.length } = {}) {
  const { width, top, bottom } = QUIET_LINE;
  const nums = values.map((v) => Number(v) || 0);
  const span = (hi ?? Math.max(...nums, 0)) - lo || 1;
  const off = Math.max(0, slots - nums.length);
  const x = (i) => (slots <= 1 ? width / 2 : ((off + i) / (slots - 1)) * width);
  return nums.map((v, i) => [Number(x(i).toFixed(1)), Number((bottom - ((v - lo) / span) * (bottom - top)).toFixed(1))]);
}

/** Per category: each series' share of the tallest bar (0..100), stacked or side by side. */
export function quietBarHeights(series, n, stacked = true) {
  const val = (ser, i) => Math.max(0, Number(ser.values[i]) || 0);
  const totals = Array.from({ length: n }, (_, i) => (stacked ? series.reduce((a, ser) => a + val(ser, i), 0) : Math.max(0, ...series.map((ser) => val(ser, i)))));
  const max = Math.max(0, ...totals) || 1;
  return Array.from({ length: n }, (_, i) => series.map((ser) => (val(ser, i) / max) * 100));
}

function quietTip(head, series, i, fmt) {
  return [head, ...series.map((ser) => `${ser.name}: ${fmt(Number(ser.values[i]) || 0)}`)].join('\n');
}

function quietXAxis(labels) {
  return h('div', { class: 'chq-x', 'aria-hidden': 'true' }, edgeLabelIndices(labels.length).map((i) => h('span', {}, labels[i])));
}

function quietBarChart({ labels, titles, series, stacked, fmt, ariaLabel, onBar }) {
  const n = labels.length;
  const heights = quietBarHeights(series, n, stacked);
  const plot = h('div', { class: `chq-plot${stacked ? '' : ' grouped'}` });
  labels.forEach((label, i) => {
    const col = h('div', { class: `chq-col${onBar ? ' clickable' : ''}`, title: quietTip((titles && titles[i]) || label, series, i, fmt) });
    const lastK = stacked ? heights[i].reduce((last, pct, k) => (pct > 0 ? k : last), -1) : -1;
    series.forEach((ser, k) => {
      const pct = heights[i][k];
      if (pct <= 0) return;
      const seg = h('i', { class: `chq-seg ${ser.cls || `ch-s${k}`}${!stacked || k === lastK ? ' top' : ''}` });
      seg.style.height = `${pct.toFixed(2)}%`;
      col.append(seg);
    });
    if (onBar) col.addEventListener('click', () => onBar(i));
    plot.append(col);
  });
  return h('div', { class: 'chq chq-bars', role: 'img', 'aria-label': ariaLabel || 'Chart' }, plot, n ? quietXAxis(labels) : null);
}

function quietLineFrame(ariaLabel, topText, bottomText) {
  const { width, height, top, mid, bottom } = QUIET_LINE;
  const svg = s('svg', { class: 'chq-svg', viewBox: `0 0 ${width} ${height}`, preserveAspectRatio: 'none' },
    s('path', { class: 'chq-grid', d: `M0 ${top}H${width}M0 ${mid}H${width}M0 ${bottom}H${width}` }));
  const plot = h('div', { class: 'chq-plot' }, svg,
    h('span', { class: 'chq-y hi', 'aria-hidden': 'true' }, topText), h('span', { class: 'chq-y lo', 'aria-hidden': 'true' }, bottomText));
  return { svg, plot, root: h('div', { class: 'chq chq-lines', role: 'img', 'aria-label': ariaLabel || 'Chart' }, plot) };
}

function quietPolyline(pts, cls, k) {
  const shown = pts.length === 1 ? [[pts[0][0] - 6, pts[0][1]], [pts[0][0] + 6, pts[0][1]]] : pts;
  return s('polyline', { class: `chq-line ${cls} k${Math.min(k, 1)}`, points: shown.map(([x, y]) => `${x},${y}`).join(' ') });
}

/** Transparent full-height strips, one per category, that carry the hover text for every series at that point. */
function quietHits(svg, n, tip) {
  const { width, height } = QUIET_LINE;
  const step = n <= 1 ? width : width / (n - 1);
  for (let i = 0; i < n; i++) {
    const x0 = n <= 1 ? 0 : Math.max(0, i * step - step / 2);
    const x1 = n <= 1 ? width : Math.min(width, i * step + step / 2);
    svg.append(s('rect', { class: 'chq-hit', x: x0.toFixed(1), y: 0, width: (x1 - x0).toFixed(1), height }, s('title', {}, tip(i))));
  }
}

function quietLineChart({ labels, titles, series, fmt, ariaLabel }) {
  const n = labels.length;
  const max = Math.max(...series.flatMap((x) => x.values.map((v) => Number(v) || 0)), 0);
  const hi = niceTicks(max).at(-1) || 1;
  const { svg, root } = quietLineFrame(ariaLabel, fmt(hi), fmt(0));
  if (!n) return root;
  series.forEach((ser, k) => svg.append(quietPolyline(quietLinePoints(ser.values, { lo: 0, hi }), ser.cls || `ch-s${k}`, k)));
  quietHits(svg, n, (i) => quietTip((titles && titles[i]) || labels[i], series, i, fmt));
  root.append(quietXAxis(labels));
  return root;
}

/**
 * Quiet only: live series that each keep their own scale (memory in MB next to a task count), drawn at the right end
 * of a `slots`-wide window as it fills. The first series' max / min label the top / bottom gridline.
 */
export function normalizedLineChart({ series, slots, ariaLabel }) {
  const first = series[0]?.values || [];
  const digits = series[0]?.digits ?? 0;
  const lo0 = first.length ? Math.min(...first) : 0;
  const hi0 = first.length ? Math.max(...first) : 0;
  const { svg, root } = quietLineFrame(ariaLabel, hi0.toFixed(digits), lo0.toFixed(digits));
  series.forEach((ser, k) => {
    if (!ser.values.length) return;
    const lo = Math.min(...ser.values); const hi = Math.max(...ser.values);
    svg.append(quietPolyline(quietLinePoints(ser.values, { lo, hi: hi === lo ? lo + 1 : hi, slots }), ser.cls || `ch-s${k}`, k));
  });
  return root;
}

// ------------------------------------------------------------------------------------------------ HUD charts

const M = { left: 52, right: 10, top: 10, bottom: 24 };

function frame(width, height, ariaLabel) {
  return s('svg', { class: 'ch', viewBox: `0 0 ${width} ${height}`, preserveAspectRatio: 'xMidYMid meet', role: 'img', 'aria-label': ariaLabel || 'Chart' });
}

function axes(svg, { width, height, max, fmt, labels, stride }) {
  const ticks = niceTicks(max);
  const top = ticks[ticks.length - 1] || 1;
  const innerH = height - M.top - M.bottom;
  const y = (v) => M.top + innerH - (v / top) * innerH;
  for (const t of ticks) {
    svg.append(s('line', { class: 'ch-grid', x1: M.left, x2: width - M.right, y1: y(t), y2: y(t) }));
    svg.append(s('text', { class: 'ch-axis', x: M.left - 6, y: y(t) + 4, 'text-anchor': 'end' }, fmt(t)));
  }
  return { y, top, innerH };
}

/** Which x labels to print so they do not overlap (at most ~8). */
export function labelStride(n, max = 8) { return Math.max(1, Math.ceil(n / max)); }

/**
 * Bars. series: [{ name, values, cls }]; stacked puts series on top of each other (e.g. prompt + completion),
 * otherwise they sit side by side. titles (optional) is the tooltip heading per category.
 */
export function barChart({ labels, titles, series, stacked = true, width = 720, height = 190, fmt = String, ariaLabel, onBar }) {
  if (isQuiet()) return quietBarChart({ labels, titles, series, stacked, fmt, ariaLabel, onBar });
  const svg = frame(width, height, ariaLabel);
  const n = labels.length;
  const totals = labels.map((_, i) => (stacked ? series.reduce((a, x) => a + (Number(x.values[i]) || 0), 0)
    : Math.max(...series.map((x) => Number(x.values[i]) || 0), 0)));
  const max = Math.max(...totals, 0);
  const { y, innerH } = axes(svg, { width, height, max, fmt, labels });
  if (!n) return svg;
  const innerW = width - M.left - M.right;
  const group = innerW / n;
  const barW = Math.min(group * 0.72, 44);
  const stride = labelStride(n);
  labels.forEach((label, i) => {
    const gx = M.left + i * group + (group - barW) / 2;
    let base = 0;
    series.forEach((ser, k) => {
      const v = Number(ser.values[i]) || 0;
      if (v <= 0) return;
      const w = stacked ? barW : barW / series.length;
      const x = stacked ? gx : gx + k * w;
      const top = stacked ? base + v : v;
      const rect = s('rect', { class: `ch-bar ${ser.cls || `ch-s${k}`}`, x: x.toFixed(1), y: y(top).toFixed(1), width: Math.max(1, w - 1).toFixed(1),
        height: Math.max(1, y(stacked ? base : 0) - y(top)).toFixed(1), rx: 2 },
      s('title', {}, `${(titles && titles[i]) || label}\n${ser.name}: ${fmt(v)}`));
      if (onBar) { rect.addEventListener('click', () => onBar(i)); rect.classList.add('clickable'); }
      svg.append(rect);
      if (stacked) base += v;
    });
    if (i % stride === 0) svg.append(s('text', { class: 'ch-axis', x: (M.left + i * group + group / 2).toFixed(1), y: height - 6, 'text-anchor': 'middle' }, label));
  });
  return svg;
}

/** Lines over categories. series: [{ name, values, cls }]. */
export function lineChart({ labels, titles, series, width = 720, height = 190, fmt = String, ariaLabel }) {
  if (isQuiet()) return quietLineChart({ labels, titles, series, fmt, ariaLabel });
  const svg = frame(width, height, ariaLabel);
  const n = labels.length;
  const max = Math.max(...series.flatMap((x) => x.values.map((v) => Number(v) || 0)), 0);
  const { y } = axes(svg, { width, height, max, fmt, labels });
  if (!n) return svg;
  const innerW = width - M.left - M.right;
  const x = (i) => M.left + (n === 1 ? innerW / 2 : (i / (n - 1)) * innerW);
  series.forEach((ser, k) => {
    const cls = ser.cls || `ch-s${k}`;
    const pts = ser.values.map((v, i) => [x(i), y(Number(v) || 0)]);
    if (pts.length > 1) svg.append(s('path', { class: `ch-line ${cls}`, d: pts.map(([px, py], i) => `${i ? 'L' : 'M'}${px.toFixed(1)},${py.toFixed(1)}`).join(' ') }));
    pts.forEach(([px, py], i) => svg.append(s('circle', { class: `ch-dot ${cls}`, cx: px.toFixed(1), cy: py.toFixed(1), r: 3 },
      s('title', {}, `${(titles && titles[i]) || labels[i]}\n${ser.name}: ${fmt(Number(ser.values[i]) || 0)}`))));
  });
  const stride = labelStride(n);
  labels.forEach((label, i) => { if (i % stride === 0) svg.append(s('text', { class: 'ch-axis', x: x(i).toFixed(1), y: height - 6, 'text-anchor': 'middle' }, label)); });
  return svg;
}
