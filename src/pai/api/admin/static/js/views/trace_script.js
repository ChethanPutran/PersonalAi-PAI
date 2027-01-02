// Traces "Script": the script of a request like a debugger shows it (trace_script_model.js has the logic). The lines
// that run now are lit, several at once when steps run side by side. Pointing at a call, or moving to it with Tab, opens
// a card with the values it got and what it gave back; a click keeps the card open. After the run the same view can be
// played again from what was recorded. Nothing here runs, stops or steps a script. Not a route: traces.js mounts it.
import { h, clear, patchInto } from '../dom.js';
import { statusChip, btn, emptyState } from '../ui.js';
import { icon } from '../icons.js';
import { fmtMs } from '../format.js';
import { buildScripts, callsAt, lineStates, lineNote, colorLines, withCalls, CALL_STATE, STATE_CHIP, NOTE } from '../trace_script_model.js';
import { valueBlock } from './trace_overview.js';

const MARK = {
  [CALL_STATE.RUNNING]: 'play', [CALL_STATE.WAITING]: 'pause', [CALL_STATE.DONE]: 'check', [CALL_STATE.FAILED]: 'close', [CALL_STATE.DENIED]: 'close',
  [CALL_STATE.CANCELLED]: 'close', [CALL_STATE.EARLIER]: 'check', [CALL_STATE.SKIPPED]: 'minus', [CALL_STATE.NOT_NEEDED]: 'minus', [CALL_STATE.NOT_RUN]: 'minus',
};
const NOTES = {
  [NOTE.NONE]: ['No script', 'This request ran no script: it was answered directly, planned as a list of steps, or it is from before plans were written as scripts.'],
  [NOTE.WRITING]: ['The script is being written', 'It appears here as soon as it starts.'],
  [NOTE.JSON]: ['Planned without a script', 'PAI planned this request as a list of steps instead. The Overview tab shows them.'],
  [NOTE.WRITTEN]: ['The script has not started', null],
  [NOTE.NO_PLACES]: ['Only the text of this script was kept', 'The trace is from before PAI recorded where each call stands, so the lines cannot be lit. The Overview and Spans tabs show what ran.'],
};
const PLAY_MS = 700;       // between two moments of a replay
const LEAVE_MS = 200;      // time to move the pointer from a call to its card
const MAX_ROUNDS = 50;     // rounds shown in a card
const cls = (state) => (state || 'none').replace(/\s+/g, '-');
const seconds = (s) => `${s.toFixed(2)} s`;

/** The tab. `onOpen(nodeId)` opens a span in the tree. {el, update(traceId, events), close()} */
export function createScriptPanel({ onOpen }) {
  const bar = h('div', { class: 'sc-bar' });
  const now = h('div', { class: 'sc-now', role: 'status' });
  const code = h('div', { class: 'sc-code', role: 'group', 'aria-label': 'Script' });
  const card = h('div', { class: 'sc-card hidden', id: 'script-card', role: 'region', 'aria-label': 'Values of this call' });
  const body = h('div', { class: 'sc-body' }, code, card);
  const el = h('div', { class: 'trace-script hidden', id: 'trace-script', role: 'tabpanel', 'aria-label': 'Script of this request' }, bar, now, body);

  let traceId = null; let scripts = []; let note = null;
  let picked = null;          // the script a person chose; null: the newest
  let at = null;              // index of the moment shown; null: as far as the trace goes
  let playing = null;         // timer of a replay
  let open = null;            // {ids, pinned}: the calls whose card is open
  let leaving = null; let drawn = '';

  const script = () => scripts[Math.min(picked ?? scripts.length - 1, scripts.length - 1)];
  const time = () => (at == null ? null : script().moments[at]);

  function update(id, events) {
    if (id !== traceId) { traceId = id; picked = null; at = null; stop(); hide(); }
    ({ scripts, note } = buildScripts(events));
    render();
  }

  // ---- replay
  function stop() { clearInterval(playing); playing = null; }
  function play() {
    if (playing) { stop(); render(); return; }
    const last = script().moments.length - 1;
    if (at == null || at >= last) at = 0;
    playing = setInterval(() => { if (at == null || at >= script().moments.length - 1) { stop(); at = null; } else at += 1; render(); }, PLAY_MS);
    render();
  }
  function goTo(index) { stop(); at = index >= script().moments.length - 1 ? null : index; render(); }

  // ---- drawing
  function render() {
    if (!scripts.length) { renderNote(); return; }
    const sc = script(); const calls = callsAt(sc, time());
    patchInto(bar, (out) => renderBar(out, sc));
    patchInto(now, (out) => renderNow(out, sc, calls));
    patchInto(code, (out) => renderCode(out, sc, calls));
    if (open) fillCard(calls);
  }

  function renderNote() {
    const [title, why] = NOTES[note.kind];
    hide(); clear(bar); clear(now);
    patchInto(code, (out) => {
      out.append(emptyState(title, [why, note.reason ? `Why: ${note.reason}.` : null].filter(Boolean).join(' '), 'code'));
      if (note.lines) out.append(...plainLines(note.lines));
    });
  }
  function plainLines(lines) {
    const colors = colorLines(lines);
    return lines.map((_, i) => h('div', { class: 'sc-line' }, h('span', { class: 'sc-gutter', 'aria-hidden': 'true' }), h('span', { class: 'sc-no' }, String(i + 1)),
      h('code', { class: 'sc-text' }, colors[i].map((p) => (p.kind ? h('span', { class: `sc-${p.kind}` }, p.text) : p.text)))));
  }

  function renderBar(out, sc) {
    if (scripts.length > 1) {
      const shown = scripts.indexOf(sc);
      out.append(h('div', { class: 'sc-pick', role: 'group', 'aria-label': 'Which script' }, scripts.map((one, i) => h('button', { type: 'button', class: 'btn sm', 'aria-pressed': String(i === shown),
        onclick: () => { stop(); hide(); at = null; picked = i === scripts.length - 1 ? null : i; render(); } }, one.label))));
    }
    const live = !sc.over; const last = sc.moments.length - 1;
    if (live) { out.append(h('span', { class: 'sc-live' }, statusChip('running', 'live'))); return; }
    if (last < 1) return;
    const shown = at ?? last;
    out.append(btn(playing ? 'Pause' : 'Replay', { ic: playing ? 'pause' : 'play', size: 'sm', title: playing ? 'Stop here' : 'Show again in which order the lines ran (nothing is run again)', onclick: play }),
      h('input', { type: 'range', class: 'sc-range', min: '0', max: String(last), step: '1', value: String(shown), 'aria-label': 'Moment of the run', 'aria-valuetext': `${seconds(sc.moments[shown] - sc.startTs)} after the start`, oninput: (e) => goTo(Number(e.target.value)) }),
      h('span', { class: 'sc-time faint' }, at == null ? `${seconds(sc.moments[last] - sc.startTs)} · end` : `${seconds(sc.moments[at] - sc.startTs)} of ${seconds(sc.moments[last] - sc.startTs)}`));
  }

  /** In words what runs, for a person who does not see the lit lines. */
  function renderNow(out, sc, calls) {
    const which = (state) => calls.filter((c) => c.state === state);
    const waiting = which(CALL_STATE.WAITING); const running = which(CALL_STATE.RUNNING);
    const say = (c) => [h('b', {}, `line ${c.line}`), ' ', h('code', {}, c.name), c.rounds ? ` (${c.done} of ${c.rounds})` : ''];
    const join = (some) => some.map((c, i) => [i ? ', ' : '', say(c)]);
    if (waiting.length) out.append(h('span', { class: 'hl-warn' }, 'Waiting for approval: ', join(waiting)));
    if (running.length) out.append(h('span', {}, running.length > 1 ? `Running side by side (${running.length}): ` : 'Running: ', join(running)));
    if (!waiting.length && !running.length) {
      const bad = calls.filter((c) => [CALL_STATE.FAILED, CALL_STATE.DENIED].includes(c.state));
      out.append(h('span', { class: bad.length ? 'err-text' : 'faint' }, bad.length ? ['Did not work: ', join(bad)] : sc.over ? 'Point at a call to see the values it got.' : 'Nothing runs at this moment.'));
    }
  }

  function renderCode(out, sc, calls) {
    const states = lineStates(sc, calls); const colors = colorLines(sc.lines);
    sc.lines.forEach((line, i) => {
      const here = calls.filter((c) => c.line === i + 1); const state = states[i];
      out.append(h('div', { class: `sc-line sc-is-${cls(state)}` },
        h('span', { class: 'sc-gutter', 'aria-hidden': 'true' }, MARK[state] && here.length ? icon(MARK[state]) : null),
        h('span', { class: 'sc-no', 'aria-hidden': 'true' }, String(i + 1)),
        h('code', { class: 'sc-text' }, withCalls(line, colors[i], here).map((p) => (p.ids ? callButton(p.text, p.ids, here)
          : p.kind ? h('span', { class: `sc-${p.kind}` }, p.text) : p.text))),
        here.length ? h('button', { type: 'button', class: 'sc-note', tabindex: '-1', 'data-ids': here.map((c) => c.id).join(' '), ...hover(here.map((c) => c.id)) }, lineNote(here).map(noteText)) : null));
    });
  }
  const noteText = (n) => h('span', { class: `sc-said sc-said-${cls(n.state)}` }, `${n.said}${n.ms != null ? ` · ${fmtMs(n.ms)}` : ''}`);
  function callButton(text, ids, here) {
    const state = here.filter((c) => ids.includes(c.id)).map((c) => c.state).join(', ');
    const isOpen = !!open && open.ids.join(' ') === ids.join(' ');
    return h('button', { type: 'button', class: 'sc-call', 'data-ids': ids.join(' '), 'aria-label': `${text}, ${state}`, 'aria-expanded': String(isOpen), 'aria-controls': 'script-card', ...hover(ids) }, text);
  }

  // ---- the card
  function hover(ids) {
    return {
      onmouseenter: (e) => { clearTimeout(leaving); if (!open?.pinned) show(ids, e.currentTarget, false); },
      onmouseleave: leave,
      onfocus: (e) => { if (!open?.pinned && e.currentTarget.matches(':focus-visible')) show(ids, e.currentTarget, false); },
      onblur: leave,
      onclick: (e) => { if (open?.pinned && open.ids.join(' ') === ids.join(' ')) hide(); else show(ids, e.currentTarget, true); },
    };
  }
  function leave() {
    clearTimeout(leaving);
    leaving = setTimeout(() => { if (open && !open.pinned && !card.contains(document.activeElement)) hide(); }, LEAVE_MS);
  }
  card.addEventListener('mouseenter', () => clearTimeout(leaving));
  card.addEventListener('mouseleave', leave);
  el.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || !open) return;
    const from = open.ids.join(' '); e.stopPropagation(); hide();
    code.querySelector(`.sc-call[data-ids="${CSS.escape(from)}"]`)?.focus();
  });

  function show(ids, from, pinned) {
    open = { ids, pinned }; drawn = '';
    card.classList.remove('hidden');
    fillCard(callsAt(script(), time()));
    place(from);
    code.querySelectorAll('.sc-call').forEach((b) => b.setAttribute('aria-expanded', String(b.dataset.ids === ids.join(' '))));
  }
  function hide() {
    clearTimeout(leaving); open = null; drawn = '';
    card.classList.add('hidden'); clear(card);
    code.querySelectorAll('.sc-call[aria-expanded="true"]').forEach((b) => b.setAttribute('aria-expanded', 'false'));
  }
  /** Under the line of the call, inside the panel. */
  function place(from) {
    const line = from.closest('.sc-line').getBoundingClientRect(); const box = body.getBoundingClientRect(); const target = from.getBoundingClientRect();
    const left = Math.max(0, Math.min(target.left - box.left, box.width - card.offsetWidth));
    card.style.left = `${left}px`; card.style.top = `${line.bottom - box.top}px`;
  }
  function fillCard(calls) {
    const shown = calls.filter((c) => open.ids.includes(c.id));
    if (!shown.length) { hide(); return; }
    const key = JSON.stringify([open.pinned, shown]);
    if (key === drawn) return;      // nothing new: what a person opened in the card stays open
    drawn = key;
    clear(card);
    card.classList.toggle('pinned', open.pinned);
    card.append(...shown.map(callCard), h('div', { class: 'sc-card-foot faint' }, open.pinned ? btn('Close', { size: 'sm', variant: 'ghost', ic: 'close', onclick: hide }) : 'Click the call to keep this open.'));
  }

  function callCard(c) {
    const one = c.rounds == null ? c.runs[0] : null;
    const head = h('div', { class: 'sc-card-head' }, statusChip(STATE_CHIP[c.state], c.state), h('b', { class: 'mono' }, c.name), c.capability ? h('code', { class: 'faint' }, c.capability) : null,
      one?.durationMs != null && one.state !== CALL_STATE.RUNNING ? h('span', { class: 'faint' }, fmtMs(one.durationMs)) : null,
      one?.nodeId ? btn('Span', { size: 'sm', variant: 'ghost', ic: 'chevron', title: 'Open this step in the Spans tab', onclick: () => { hide(); onOpen(one.nodeId); } }) : null);
    const why = { [CALL_STATE.NOT_NEEDED]: 'The script did not come to this call.', [CALL_STATE.NOT_YET]: 'The script has not come to this call yet.', [CALL_STATE.NOT_RUN]: 'The run ended before this call.',
      [CALL_STATE.EARLIER]: 'This call was made before. Its result was used again and the call was not repeated.', [CALL_STATE.SKIPPED]: c.why ? `Skipped: ${c.why}` : 'Skipped.' }[c.state];
    const parts = [head, why ? h('div', { class: 'faint' }, why) : null, c.error && c.state === CALL_STATE.FAILED ? h('div', { class: 'err-text' }, c.error) : null];
    if (c.rounds == null) parts.push(c.state === CALL_STATE.EARLIER ? null : runBlock(one ?? { given: c.given, state: c.state, output: null, error: null }));
    else if (!c.rounds && c.state !== CALL_STATE.NOT_YET) parts.push(h('div', { class: 'faint' }, 'The loop had nothing to go through.'));
    else if (c.state === CALL_STATE.NOT_YET) parts.push(givenTable(c.given, c.state));
    else parts.push(h('div', { class: 'faint' }, `In a loop: ${c.done} of ${c.rounds} rounds are over.`), ...c.runs.slice(0, MAX_ROUNDS).map((r) => roundBlock(r, c.rounds)),
      c.runs.length > MAX_ROUNDS ? h('div', { class: 'faint' }, `and ${c.runs.length - MAX_ROUNDS} more rounds (the Overview tab has all of them)`) : null);
    return h('div', { class: 'sc-card-call' }, parts);
  }
  function roundBlock(r, of) {
    const first = r.given.find((g) => g.written && g.known);
    return h('details', { class: 'sc-round', open: of <= 3 || [CALL_STATE.FAILED, CALL_STATE.DENIED, CALL_STATE.WAITING].includes(r.state) },
      h('summary', {}, h('span', { class: `sc-said sc-said-${cls(r.state)}` }, `${r.index + 1}. ${r.state}`), first ? h('code', {}, ` ${String(first.value).slice(0, 80)}`) : null,
        r.durationMs != null && ![CALL_STATE.RUNNING, CALL_STATE.NOT_YET].includes(r.state) ? h('span', { class: 'faint' }, ` · ${fmtMs(r.durationMs)}`) : null),
      runBlock(r));
  }
  function runBlock(r) {
    const over = ![CALL_STATE.NOT_YET, CALL_STATE.RUNNING, CALL_STATE.WAITING, CALL_STATE.NOT_NEEDED, CALL_STATE.SKIPPED, CALL_STATE.NOT_RUN].includes(r.state);
    return h('div', { class: 'sc-run' }, givenTable(r.given, r.state), r.reused && over ? h('div', { class: 'faint' }, 'The same call was made before: its result was used again.') : null,
      r.error && (over || r.state === CALL_STATE.SKIPPED) ? h('div', { class: 'err-text' }, r.error) : null,
      over && !r.error ? valueBlock('Gave back', r.output) : null);
  }
  /** Each parameter: its name, how the script writes it, and its value. */
  function givenTable(given, state) {
    if (!given.length) return h('div', { class: 'faint' }, 'No values are passed.');
    const due = ![CALL_STATE.NOT_YET, CALL_STATE.NOT_NEEDED, CALL_STATE.NOT_RUN, CALL_STATE.SKIPPED].includes(state);
    const unknown = (g) => (!due ? 'worked out when the script comes here'
      : g.kind ? `${g.kind}, ${g.size} bytes; the trace does not keep the value (setting tracing.tool_results)` : g.from.length ? 'the file or value that step made' : 'the trace does not have the value');
    return h('dl', { class: 'sc-given' }, given.map((g) => [
      h('dt', {}, h('code', {}, g.name)),
      h('dd', {}, g.written ? h('div', {}, h('code', { class: 'sc-written' }, g.written), g.from.length ? h('span', { class: 'faint' }, ` ${origin(g.from)}`) : null) : g.from.length ? h('div', { class: 'faint' }, origin(g.from)) : null,
        g.known && (due || !g.written) ? valueOf(g.value) : h('span', { class: 'faint' }, unknown(g)))]));
  }
  /** Which lines a value comes from: a person sees lines, not the ids of steps. */
  function origin(steps) {
    const lines = [...new Set(script().calls.filter((c) => steps.includes(c.id)).map((c) => c.line))];
    return lines.length ? `from the result of line ${lines.join(', ')}` : `from ${steps.join(', ')}`;
  }
  function valueOf(value) {
    if (typeof value === 'string' && /^\*\*\*.*\*\*\*$/.test(value)) return h('span', { class: 'faint' }, 'the trace does not keep this value: it is private');
    const short = typeof value !== 'object' || value == null;
    const text = typeof value === 'string' ? `"${value}"` : String(value);
    return short && text.length <= 200 && !text.includes('\n') ? h('code', { class: 'sc-value' }, text) : valueBlock('Value', value);
  }

  return { el, update, close() { stop(); hide(); } };
}
