// Pure helpers for the quiet look of the Observe views (Traces, trace detail, Raw JSON, Tasks, Active Tasks; PAI-FE-011
// phase 8, A1). No DOM: the views build elements from what these return, and node tests cover them.

const pad = (n) => String(n).padStart(2, '0');
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/** "Today 21:14", "Yesterday 21:30" or "12 Dec 09:15" (the boards' Started / Created column). `when` is a Date,
 *  an ISO string or epoch seconds (trace summaries). */
export function fmtDayTime(when, now = new Date()) {
  if (when == null || when === '') return '—';
  const d = typeof when === 'number' ? new Date(when * 1000) : new Date(when);
  if (Number.isNaN(d.getTime())) return '—';
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  const day = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day(now) - day(d)) / 86400000);
  if (diff === 0) return `Today ${hm}`;
  if (diff === 1) return `Yesterday ${hm}`;
  return `${d.getDate()} ${MONTHS[d.getMonth()]} ${hm}`;
}

/** Traces whose goal, name, id or user contains `query` (case ignored); an empty query keeps them all. */
export function filterTraces(traces, query) {
  const q = String(query || '').trim().toLowerCase();
  if (!q) return traces;
  return traces.filter((t) => [t.goal, t.name, t.trace_id, t.user_id].some((v) => v && String(v).toLowerCase().includes(q)));
}

/** The grey line under a trace's goal: its id and how it arrived ("demo_e45 · voice"). */
export function traceSubline(t) {
  return [t.trace_id, t.mode || null].filter(Boolean).join(' · ');
}

/** Step counts from planVsReality rows: "2 done · 1 failed" (the trace header's Steps cell). */
export function stepSummary(rows) {
  if (!rows || !rows.length) return '—';
  const n = (pred) => rows.filter(pred).length;
  const parts = [];
  const done = n((r) => r.status === 'completed');
  const failed = n((r) => r.status === 'failed');
  const running = n((r) => r.status === 'running');
  const other = rows.length - done - failed - running;
  if (done) parts.push(`${done} done`);
  if (running) parts.push(`${running} running`);
  if (failed) parts.push(`${failed} failed`);
  if (other) parts.push(`${other} other`);
  return parts.join(' · ');
}

/** The header's one-line account of a trace: "Failed at step 3 of 4 · user · 21:14:07" style parts, without the
 *  ones that are unknown. */
export function traceHeadline(summary, rows, when) {
  const st = String(summary?.status || '');
  const parts = [];
  const failedAt = rows ? rows.findIndex((r) => r.status === 'failed') : -1;
  if (st === 'failed' && failedAt >= 0) parts.push(`Failed at step ${failedAt + 1} of ${rows.length}`);
  else if (st) parts.push(st.charAt(0).toUpperCase() + st.slice(1));
  if (summary?.user_id) parts.push(summary.user_id);
  if (summary?.mode) parts.push(`by ${summary.mode}`);
  if (when) parts.push(when);
  return parts.join(' · ');
}

/** The status tile of a trace header: colour tone and icon name. */
export function statusTile(status) {
  if (status === 'failed') return { tone: 'red', ic: 'xcircle' };
  if (status === 'running') return { tone: 'blue', ic: 'play' };
  if (status === 'cancelled') return { tone: 'gray', ic: 'stop' };
  return { tone: 'green', ic: 'check' };
}

const TOKEN = /("(?:[^"\\]|\\.)*")(\s*:)?|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)|\b(true|false|null)\b|([{}[\],:])|(\s+)|([^\s"{}[\],:]+)/g;

/** One line of pretty-printed JSON as tokens for colouring: key, str, num, lit, punct, space, text. Joining the
 *  values gives the line back unchanged. */
export function jsonLineTokens(line) {
  const out = [];
  for (const m of String(line).matchAll(TOKEN)) {
    if (m[1] !== undefined) {
      out.push({ t: m[2] ? 'key' : 'str', v: m[1] });
      if (m[2]) out.push({ t: 'punct', v: m[2] });
    } else if (m[3] !== undefined) out.push({ t: 'num', v: m[3] });
    else if (m[4] !== undefined) out.push({ t: 'lit', v: m[4] });
    else if (m[5] !== undefined) out.push({ t: 'punct', v: m[5] });
    else if (m[6] !== undefined) out.push({ t: 'space', v: m[6] });
    else out.push({ t: 'text', v: m[7] });
  }
  return out;
}

/** "114 lines · 2.4 KB" for a block of text. */
export function textStats(text) {
  const s = String(text || '');
  if (!s) return '';
  const lines = s.split('\n').length;
  const bytes = new TextEncoder().encode(s).length;
  const size = bytes >= 1024 ? `${(bytes / 1024).toFixed(1)} KB` : `${bytes} B`;
  return `${lines} line${lines === 1 ? '' : 's'} · ${size}`;
}
