// Pure logic (no DOM) for the Traces "Script" tab: the script of a request like a debugger shows it (PAI-OBS-014). Input:
// the trace's events. Each `dag.execute` span that ran a script holds its lines and where the call of each step stands
// (`script`, written by src/pai/planning/script/trace_view.py); the spans under it say which steps ran, when, with what.
// A script that was written again (a later stage, a repair) is a script of its own. Values are shown as the trace stores
// them: what may be kept is decided when it is recorded (`tracing.tool_results`), never here.
import { buildFlatTree } from './trace_tree.js';
import { buildOverview, TOOL_STATUS } from './trace_overview_model.js';

/** What became of a call, or of one round of it. */
export const CALL_STATE = Object.freeze({
  NOT_YET: 'not yet', RUNNING: 'running', WAITING: 'waiting for approval', DONE: 'done', FAILED: 'failed', DENIED: 'denied',
  CANCELLED: 'cancelled', SKIPPED: 'skipped', NOT_NEEDED: 'not needed', EARLIER: 'earlier result', NOT_RUN: 'not run',
});
/** Chip class for each state (the existing `.chip.<class>` colours). */
export const STATE_CHIP = Object.freeze({
  'not yet': 'pending', running: 'running', 'waiting for approval': 'paused', done: 'completed', failed: 'failed', denied: 'failed',
  cancelled: 'cancelled', skipped: 'skipped', 'not needed': 'neutral', 'earlier result': 'info', 'not run': 'neutral',
});
/** Of several calls on one line, or rounds of one call, the one a person has to see first. */
const FIRST_SEEN = [CALL_STATE.WAITING, CALL_STATE.RUNNING, CALL_STATE.FAILED, CALL_STATE.DENIED, CALL_STATE.CANCELLED, CALL_STATE.DONE,
  CALL_STATE.EARLIER, CALL_STATE.SKIPPED, CALL_STATE.NOT_YET, CALL_STATE.NOT_NEEDED, CALL_STATE.NOT_RUN];
const STATE_OF_TOOL = {
  [TOOL_STATUS.COMPLETED]: CALL_STATE.DONE, [TOOL_STATUS.FAILED]: CALL_STATE.FAILED, [TOOL_STATUS.TIMEOUT]: CALL_STATE.FAILED,
  [TOOL_STATUS.DENIED]: CALL_STATE.DENIED, [TOOL_STATUS.CANCELLED]: CALL_STATE.CANCELLED, [TOOL_STATUS.RUNNING]: CALL_STATE.RUNNING,
  [TOOL_STATUS.AWAITING]: CALL_STATE.WAITING,
};
/** What the page says when there is no script that ran. */
export const NOTE = Object.freeze({ NONE: 'none', WRITING: 'writing', JSON: 'json', WRITTEN: 'written', NO_PLACES: 'no places' });

const COMPUTED = '$computed';   // pai.planning.script: a value the script works out when the step is due
const REF = '$ref';
const ROUND = '#';              // `c3#0`: the first round of c3

const list = (v) => (Array.isArray(v) ? v : []);
const ended = (n) => (n.rawEvents || []).some((e) => e.kind === 'span.end' || e.kind === 'trace.end');
const text = (v) => (v == null || v === '' ? null : typeof v === 'string' ? v : v.message || JSON.stringify(v));
const firstSeen = (states) => FIRST_SEEN.find((s) => states.includes(s)) ?? null;

/** What a call was given: every parameter with its text in the script and its value, when the trace has it. */
function given(parameters, seen) {
  const records = new Map(list(seen?.inputs).map((r) => [r.param, r]));
  return Object.entries(parameters || {}).map(([name, value]) => {
    const marker = value && typeof value === 'object' && !Array.isArray(value) ? value : {};
    if (COMPUTED in marker) {
      const known = seen?.values && name in seen.values;
      const r = records.get(name);
      return { name, written: String(marker[COMPUTED]), known: !!known, value: known ? seen.values[name] : null, from: list(r?.from_steps), kind: r?.kind ?? null, size: r?.size_bytes ?? null };
    }
    if (REF in marker) return { name, written: null, known: false, value: null, from: [marker[REF]?.task].filter(Boolean), kind: null, size: null };
    return { name, written: null, known: true, value, from: list(records.get(name)?.from_steps), kind: null, size: null };
  });
}

/** One call that was made: its `dag.task` span, with what the tool row of the overview knows about it. */
function runOf(node, tool, seen, parameters, confirm) {
  const a = node.attributes || {}; const over = ended(node);
  const view = a.result && typeof a.result === 'object' ? a.result : {};
  let state = tool ? STATE_OF_TOOL[tool.status] || CALL_STATE.RUNNING : CALL_STATE.DONE;
  const error = text(tool?.error) || text(node.error) || (view.success === false ? text(view.error) || 'failed' : null);
  if (!over && state !== CALL_STATE.WAITING) state = CALL_STATE.RUNNING;
  else if (over && error && (state === CALL_STATE.DONE || state === CALL_STATE.RUNNING)) state = CALL_STATE.FAILED;
  else if (over && state === CALL_STATE.RUNNING) state = CALL_STATE.DONE;
  return {
    id: String(a.task_id ?? ''), nodeId: tool?.nodeId ?? node.id, state, startTs: node.startTs, endTs: over ? node.endTs : null,
    durationMs: over ? node.duration_ms : null, given: given(parameters, seen), output: tool?.output ?? view.output ?? null, error,
    deviceId: tool?.deviceId ?? view.device_id ?? null, reused: a.reused === true,
    waited: confirm ? { from: confirm.startTs, to: ended(confirm) ? confirm.endTs : null } : null,
  };
}

/** One script that ran: {nodeId, label, lines, calls, over, startTs, endTs, moments}. */
function scriptOf(node, label, under, tools, traceOver) {
  const a = node.attributes; const over = ended(node) || traceOver;
  const steps = new Map(list(a.tasks).map((t) => [t.id, t]));
  const prepared = new Map(); const runs = new Map(); const loops = new Map();
  for (const n of under) {
    const id = String(n.attributes?.task_id ?? '');
    if (n.name.startsWith('script.prepare:')) prepared.set(id, n);          // asked again: the last answer counts
    else if (n.name.startsWith('dag.rounds:')) loops.set(id, n);
    else if (n.name.startsWith('dag.task:')) { const of = id.split(ROUND)[0]; if (!runs.has(of)) runs.set(of, []); runs.get(of).push(n); }
  }
  const notNeeded = new Set(list(a.not_needed)); const reused = new Set(list(a.reused)); const skipped = a.skipped_reasons || {};
  const confirms = under.filter((n) => n.name === 'task.confirm');
  const parentOf = new Map(under.map((n) => [n.id, n.parentId]));
  const isUnder = (n, top) => { for (let p = n.parentId; p; p = parentOf.get(p)) if (p === top) return true; return false; };

  const calls = list(a.script.calls).map((place) => {
    const step = steps.get(place.id) || {}; const ready = prepared.get(place.id); const loop = loops.get(place.id);
    const seen = ready?.attributes || {};
    const rounds = Array.isArray(seen.rounds) ? seen.rounds : null;
    const made = (runs.get(place.id) || []).map((n) => {
      const index = Number(String(n.attributes?.task_id ?? '').split(ROUND)[1]);
      const own = rounds ? rounds[index] : seen;
      return { index: rounds ? index : null, ...runOf(n, tools.get(n.id), own, step.parameters, confirms.filter((c) => isUnder(c, n.id)).pop()) };
    });
    if (rounds) rounds.forEach((r, index) => {
      if (made.some((m) => m.index === index)) return;
      const why = r.needs ? `needs the result of ${r.needs}, which has none` : r.problem || null;
      made.push({ index, id: `${place.id}${ROUND}${index}`, nodeId: null, state: why ? CALL_STATE.SKIPPED : over ? CALL_STATE.NOT_RUN : CALL_STATE.NOT_YET, startTs: null, endTs: null,
        durationMs: null, given: given(step.parameters, r), output: null, error: why, deviceId: null, reused: false, waited: null });
    });
    made.sort((x, y) => (x.index ?? 0) - (y.index ?? 0));
    const problem = text(loop?.error) || text(ready?.error);
    return {
      id: place.id, tool: place.tool, name: place.name, line: place.line, lastLine: place.last_line, column: place.column, endColumn: place.end_column,
      capability: step.capability ?? null, deviceId: step.preferred_device ?? null, given: given(step.parameters, rounds ? null : seen), rounds: rounds ? rounds.length : null,
      runs: made, preparedTs: ready && ended(ready) ? ready.endTs : null, error: problem,
      earlier: place.earlier ?? (reused.has(place.id) ? place.id : null), needed: !(notNeeded.has(place.id) || seen.outcome === 'NotNeeded'), why: text(skipped[place.id]) || (seen.needs ? `needs the result of ${seen.needs}, which has none` : null),
    };
  });
  const script = { nodeId: node.id, label, lines: list(a.script.lines).map(String), calls, over, startTs: node.startTs, endTs: ended(node) ? node.endTs : null };
  return { ...script, moments: momentsOf(script) };
}

/** The times at which something changed, in order: the steps of a replay. */
function momentsOf(script) {
  const times = new Set([script.startTs]);
  for (const c of script.calls) {
    if (c.preparedTs != null && !c.runs.length) times.add(c.preparedTs);
    for (const r of c.runs) for (const t of [r.startTs, r.waited?.from, r.waited?.to, r.endTs]) if (t != null) times.add(t);
  }
  const all = [...times].sort((x, y) => x - y);
  // Two changes within a few milliseconds are one to a person: the later one stands for both.
  return all.filter((t, i) => i === all.length - 1 || all[i + 1] - t > 0.005);
}

/** The state of one made call at a time (null: now). */
function runAt(run, at) {
  if (at == null) return run.state;
  if (run.startTs == null) return run.state;      // a round that was never made
  if (at < run.startTs) return CALL_STATE.NOT_YET;
  if (run.waited && at >= run.waited.from && (run.waited.to == null || at < run.waited.to)) return CALL_STATE.WAITING;
  return run.endTs == null || at < run.endTs ? CALL_STATE.RUNNING : run.state;
}

/** The calls of a script with their state at a time (null: as far as the trace goes): {...call, state, runs, done}. */
export function callsAt(script, at = null) {
  return script.calls.map((c) => {
    const runs = c.runs.map((r) => ({ ...r, state: runAt(r, at) }));
    const reached = at == null || (c.preparedTs != null && at >= c.preparedTs) || runs.some((r) => r.startTs != null && r.startTs <= at);
    const atEnd = at == null || (script.moments.length > 0 && at >= script.moments[script.moments.length - 1]);
    let state;
    if (c.earlier) state = CALL_STATE.EARLIER;
    else if (runs.length && reached) {
      state = firstSeen(runs.map((r) => r.state));
      const left = runs.some((r) => r.state === CALL_STATE.NOT_YET);
      if (left && state !== CALL_STATE.WAITING) state = CALL_STATE.RUNNING;   // rounds still to come
    } else if (c.error && reached) state = CALL_STATE.FAILED;
    else if (!c.needed && (reached || atEnd)) state = CALL_STATE.NOT_NEEDED;
    else if (c.why && (reached || atEnd)) state = CALL_STATE.SKIPPED;
    else if (c.rounds === 0 && reached) state = CALL_STATE.DONE;             // a loop over nothing
    else state = script.over && atEnd ? CALL_STATE.NOT_RUN : CALL_STATE.NOT_YET;
    const over = runs.filter((r) => ![CALL_STATE.NOT_YET, CALL_STATE.RUNNING, CALL_STATE.WAITING].includes(r.state)).length;
    return { ...c, runs, state, done: over };
  });
}

/** Per line (index 0 = line 1) the state to show, or null for a line without a call. */
export function lineStates(script, calls) {
  return script.lines.map((_, i) => firstSeen(calls.filter((c) => c.line <= i + 1 && i + 1 <= c.lastLine).map((c) => c.state)));
}

/** The state of a call in words; of one in a loop also how many rounds of it. */
function said(c) {
  if (c.rounds == null || c.state === CALL_STATE.NOT_YET) return c.state;
  const bad = c.runs.filter((r) => [CALL_STATE.FAILED, CALL_STATE.DENIED].includes(r.state)).length;
  if ([CALL_STATE.RUNNING, CALL_STATE.WAITING].includes(c.state)) return `${c.state}, ${c.done} of ${c.rounds} over${bad ? `, ${bad} did not work` : ''}`;
  const many = [CALL_STATE.FAILED, CALL_STATE.DENIED].includes(c.state) ? bad : c.runs.filter((r) => r.state === c.state).length;
  return `${many} of ${c.rounds} ${c.state}`;
}

/** What stands behind a line: how often and how long the calls that begin there ran. */
export function lineNote(calls) {
  return calls.map((c) => {
    const ms = c.runs.length && c.runs.every((r) => r.endTs != null && r.startTs != null) && c.done === c.runs.length
      ? (Math.max(...c.runs.map((r) => r.endTs)) - Math.min(...c.runs.map((r) => r.startTs))) * 1000 : null;
    return { id: c.id, state: c.state, said: said(c), ms };
  });
}

/**
 * Everything the tab shows: {scripts, note}. `scripts` are those that ran, in order. Without one, `note` says why:
 * {kind: NOTE.*, reason, lines} (`lines`: the text of a script that was written but did not run, or ran before the trace
 * kept the places of the calls).
 */
export function buildScripts(events) {
  const nodes = buildFlatTree(events || []).map((r) => r.node);
  if (!nodes.length) return { scripts: [], note: { kind: NOTE.NONE, reason: null, lines: null } };
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const dags = nodes.filter((n) => n.name === 'dag.execute' && Array.isArray(n.attributes?.script?.lines)).sort((x, y) => x.startTs - y.startTs);
  const traceOver = nodes.some((n) => n.kind === 'trace.start' && ended(n));
  if (!dags.length) return { scripts: [], note: noteOf(nodes, traceOver) };
  const tools = new Map(buildOverview(events).tools.filter((t) => t.dagNodeId).map((t) => [t.dagNodeId, t]));
  const ownerOf = (n) => { for (let p = byId.get(n.parentId); p; p = byId.get(p.parentId)) if (p.name === 'dag.execute') return p.id; return null; };
  const under = new Map(dags.map((d) => [d.id, []]));
  for (const n of nodes) under.get(ownerOf(n))?.push(n);
  const scripts = dags.map((d, i) => scriptOf(d, dags.length === 1 ? 'Script' : i ? `Written again (${i + 1})` : 'First script', under.get(d.id), tools, traceOver));
  return { scripts, note: null };
}

function noteOf(nodes, traceOver) {
  const author = nodes.filter((n) => n.name === 'planner.script').pop();
  const planned = nodes.filter((n) => n.name === 'planner.script_plan').pop();
  const plan = nodes.map((n) => n.attributes?.plan).find((p) => typeof p?.metadata?.script?.text === 'string');
  const textOf = typeof author?.attributes?.script === 'string' ? author.attributes.script : plan?.metadata.script.text ?? null;
  const lines = textOf == null ? null : textOf.split('\n');
  if (planned?.attributes?.outcome === 'fallback') {
    return { kind: NOTE.JSON, reason: [planned.attributes.fallback_reason?.replace(/_/g, ' '), planned.attributes.fallback_detail].filter(Boolean).join(': ') || null, lines };
  }
  if (plan && nodes.some((n) => n.name === 'dag.execute')) return { kind: NOTE.NO_PLACES, reason: null, lines };
  if (lines) return { kind: NOTE.WRITTEN, reason: null, lines };
  if ((author || planned) && !traceOver) return { kind: NOTE.WRITING, reason: null, lines: null };
  return { kind: NOTE.NONE, reason: null, lines: null };
}

// ---- the text

const KEYWORDS = 'False|None|True|and|as|break|continue|def|elif|else|except|finally|for|from|if|import|in|is|lambda|not|or|pass|return|try|while|with';
const TOKEN = new RegExp(`("""|''')|(#.*)|([rfbRFB]{0,2}(?:"(?:\\\\.|[^"\\\\])*"|'(?:\\\\.|[^'\\\\])*'))|\\b(${KEYWORDS})\\b|(?<![\\w.])(\\d[\\d_]*(?:\\.\\d+)?)|(@\\w+)`, 'g');
const KINDS = [null, 'string', 'comment', 'string', 'keyword', 'number', 'decorator'];

/** Each line as pieces {start, text, kind}; kind: comment, string, keyword, number, decorator, or null. */
export function colorLines(lines) {
  let open = null;   // the quotes of a text over several lines
  return lines.map((line) => {
    const out = []; let at = 0;
    const put = (to, kind) => { if (to > at) out.push({ start: at, text: line.slice(at, to), kind }); at = Math.max(at, to); };
    while (at < line.length || open) {
      if (open) {
        const end = line.indexOf(open, at);
        put(end < 0 ? line.length : end + 3, 'string');
        if (end < 0) break;
        open = null;
        continue;
      }
      TOKEN.lastIndex = at;
      const m = TOKEN.exec(line);
      if (!m) { put(line.length, null); break; }
      put(m.index, null);
      const kind = KINDS[m.findIndex((g, i) => i && g != null)];
      put(m.index + m[0].length, kind);
      if (m[1]) open = m[1];
    }
    return out;
  });
}

/**
 * The pieces of a line with the names of its calls apart: a piece of a call has `ids`. A name that does not stand where
 * the trace says (a secret was blanked before it) is left out; the calls are still reached from the end of the line.
 */
export function withCalls(line, pieces, calls) {
  const places = new Map();
  for (const c of calls) {
    if (line.slice(c.column, c.endColumn) !== c.name || !c.name) continue;
    const key = `${c.column}:${c.endColumn}`;
    if (places.has(key)) places.get(key).ids.push(c.id); else places.set(key, { start: c.column, end: c.endColumn, ids: [c.id] });
  }
  const out = []; let at = 0;
  const plain = (from, to) => {
    for (const p of pieces) {
      const a = Math.max(from, p.start); const b = Math.min(to, p.start + p.text.length);
      if (b > a) out.push({ text: line.slice(a, b), kind: p.kind, ids: null });
    }
  };
  for (const p of [...places.values()].sort((x, y) => x.start - y.start)) {
    if (p.start < at) continue;
    plain(at, p.start);
    out.push({ text: line.slice(p.start, p.end), kind: 'call', ids: p.ids });
    at = p.end;
  }
  plain(at, line.length);
  return out;
}
