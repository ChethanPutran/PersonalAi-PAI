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

/** Traces whose goal, name, id, user, channel or device contains `query` (case ignored); an empty query keeps them all. */
export function filterTraces(traces, query) {
  const q = String(query || '').trim().toLowerCase();
  if (!q) return traces;
  return traces.filter((t) => [t.goal, t.name, t.trace_id, t.user_id, t.channel, t.device_name].some((v) => v && String(v).toLowerCase().includes(q)));
}

/** A device's label in a trace row: its name, else the start of its id ("" when the trace names none). */
export function traceDevice(t) {
  if (t.device_name) return t.device_name;
  return t.device_id ? String(t.device_id).slice(0, 8) : '';
}

/** The grey line under a trace's goal, as on the board: id, channel and device ("req_8f2c41 · chat · Desk Linux").
 *  Older summaries without a channel fall back to how it arrived (mode). */
export function traceSubline(t) {
  return [t.trace_id, t.channel || t.mode || null, traceDevice(t) || null].filter(Boolean).join(' · ');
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

/** A value as the short text of a table cell: "12 items", "path: ~/Reports, sort: modified", a cut string; "—" for
 *  nothing. The full value stays in the row's details. */
export function shortValue(v, max = 60) {
  if (v == null || v === '') return '—';
  const cut = (s) => (s.length > max ? `${s.slice(0, max - 1)}…` : s);
  if (typeof v === 'string') return cut(v.replace(/\s+/g, ' ').trim());
  if (Array.isArray(v)) return `${v.length} item${v.length === 1 ? '' : 's'}`;
  if (typeof v === 'object') {
    const part = (x) => (x == null ? 'null' : Array.isArray(x) ? `[${x.length}]` : typeof x === 'object' ? '{…}' : String(x));
    const keys = Object.keys(v);
    return keys.length ? cut(keys.map((k) => `${k}: ${part(v[k])}`).join(', ')) : '—';
  }
  return cut(String(v));
}

/** The quiet overview's one "Tasks and tool calls" table (board AdminTraceDetail): each planned or run task with
 *  the tool call that ran it (device, input, output), then the tool calls no task owns (an agent's, a direct one).
 *  A task and a call are the same step when they share the span or the task id, within one trace. */
export function taskToolRows(ov) {
  const tools = ov?.tools || [];
  const used = new Set();
  const rows = [];
  for (const g of ov?.tasks || []) {
    for (const t of g.tasks || []) {
      const k = tools.findIndex((c, i) => !used.has(i) && c.traceId === t.traceId
        && ((t.nodeId && (c.nodeId === t.nodeId || c.anchorNodeId === t.nodeId)) || (c.taskId && c.taskId === t.id)));
      const call = k >= 0 ? tools[k] : null;
      if (call) used.add(k);
      rows.push({ step: t.id, capability: t.capability, deviceId: call?.deviceId ?? null, input: call?.input ?? null,
        output: call?.output ?? null, status: call?.status ?? t.status, durationMs: call?.durationMs ?? t.durationMs,
        error: call?.error ?? t.error, group: g.label, tainted: !!t.tainted, call, traceId: t.traceId, nodeId: call?.nodeId ?? t.nodeId });
    }
  }
  tools.forEach((c, i) => {
    if (used.has(i)) return;
    rows.push({ step: c.taskId || null, capability: c.capability, deviceId: c.deviceId, input: c.input, output: c.output,
      status: c.status, durationMs: c.durationMs, error: c.error, group: c.via || null, tainted: false, call: c, traceId: c.traceId, nodeId: c.nodeId });
  });
  return rows;
}

/** The line under "Tasks and tool calls": "Plan versus what happened · 2 stages · no replan". */
export function taskToolHeadline(totals) {
  const stages = 1 + Number(totals?.stages || 0);   // the first plan, plus each later stage
  const replans = Number(totals?.replans || 0);
  return ['Plan versus what happened', `${stages === 1 ? 'stage 1' : `${stages} stages`}`, replans ? `${replans} replan${replans === 1 ? '' : 's'}` : 'no replan'].join(' · ');
}
