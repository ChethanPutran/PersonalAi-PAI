// The Script tab of Traces (PAI-OBS-014), on what PAI wrote for a real run: fixtures/script_trace.json.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { buildScripts, callsAt, lineStates, lineNote, colorLines, withCalls, CALL_STATE, STATE_CHIP, NOTE } from '../../../src/pai/api/admin/static/js/trace_script_model.js';

const recorded = () => JSON.parse(readFileSync(new URL('./fixtures/script_trace.json', import.meta.url), 'utf8'));
const states = (calls) => Object.fromEntries(calls.map((c) => [c.id, c.state]));
const S = CALL_STATE;
const untilTime = (events, t) => events.filter((e) => e.timestamp <= t);
const ended = (events, name, id) => events.find((e) => e.kind === 'span.end' && e.name === name && (!id || e.attributes.task_id === id));
const started = (events, name) => events.find((e) => e.kind === 'span.start' && e.name === name);

test('a run that is over: every call with what became of it', () => {
  const { scripts, note } = buildScripts(recorded());
  assert.equal(note, null);
  assert.equal(scripts.length, 1);
  assert.equal(scripts[0].over, true);
  assert.deepEqual(states(callsAt(scripts[0])), { c1: S.DONE, c2: S.DONE, c3: S.DONE, c4: S.NOT_NEEDED, c5: S.DONE, c6: S.DONE });
});

test('live: the lines that run now are lit together', () => {
  const all = recorded();
  const events = untilTime(all, ended(all, 'script.prepare:c4').timestamp + 0.01);
  const script = buildScripts(events).scripts[0];
  const calls = callsAt(script);
  assert.equal(script.over, false);
  assert.deepEqual(states(calls), { c1: S.DONE, c2: S.RUNNING, c3: S.RUNNING, c4: S.NOT_NEEDED, c5: S.NOT_YET, c6: S.NOT_YET });
  const lit = lineStates(script, calls).flatMap((s, i) => (s === S.RUNNING ? [i + 1] : []));
  assert.deepEqual(lit, [3, 6, 7, 8, 9]);   // the call of line 6 is written over four lines
  const path = calls[2].runs[0].given.find((g) => g.name === 'path');
  assert.deepEqual([path.written, path.value, path.from], ['f.path', '/data/pai/logs/app.log', ['c1']]);   // known before the call ends
});

test('a replay shows what a live view showed at that time', () => {
  const all = recorded(); const script = buildScripts(all).scripts[0];
  for (const t of script.moments.slice(0, -1)) {
    assert.deepEqual(states(callsAt(script, t)), states(callsAt(buildScripts(untilTime(all, t)).scripts[0])), `at ${t}`);
  }
  assert.deepEqual(states(callsAt(script, script.moments.at(-1))), states(callsAt(script)));
});

test('the values of a call, and what it gave back', () => {
  const calls = callsAt(buildScripts(recorded()).scripts[0]);
  const message = calls[5].runs[0].given.find((g) => g.name === 'message');
  assert.equal(message.value, 'é app.log: 2, web.log: 1');
  assert.deepEqual(message.from, ['c1', 'c3']);
  assert.equal(calls[2].rounds, 2);
  assert.equal(calls[2].runs[0].output.data.matches, 2);
});

test('a value the trace does not keep is said to be unknown, never guessed', () => {
  const events = recorded();
  for (const e of events) { delete e.attributes.values; e.attributes.rounds?.forEach((r) => delete r.values); }
  const message = callsAt(buildScripts(events).scripts[0])[5].runs[0].given.find((g) => g.name === 'message');
  assert.equal(message.known, false);
  assert.equal(message.value, null);
  assert.deepEqual([message.kind, message.from], ['text', ['c1', 'c3']]);
});

test('waiting for approval is seen before anything else, one failed round is counted', () => {
  const all = recorded(); const run = started(all, 'task_runner.run:files.write');
  const events = untilTime(all, run.timestamp + 0.01);
  Object.assign(ended(events, 'dag.task:files.grep', 'c3#1').attributes, { result: { success: false, error: 'file_not_found', output: null } });
  events.push({ span_id: 'ask', parent_span_id: run.span_id, kind: 'span.start', name: 'task.confirm', timestamp: run.timestamp + 0.001, attributes: {} });
  const script = buildScripts(events).scripts[0]; const calls = callsAt(script);
  assert.equal(calls[4].state, S.WAITING);
  assert.equal(calls[2].state, S.FAILED);
  assert.equal(calls[2].runs[1].error, 'file_not_found');
  assert.equal(lineNote([calls[2]])[0].said, '1 of 2 failed');
  assert.equal(lineStates(script, calls)[12], S.WAITING);
});

test('a call whose value has no source, a loop over nothing, and a round that cannot start', () => {
  const events = recorded();
  const loop = ended(events, 'script.prepare:c3').attributes;
  loop.rounds[1] = { needs: 'c2' };
  let out = events.filter((e) => e.attributes.task_id !== 'c3#1');
  assert.deepEqual(callsAt(buildScripts(out).scripts[0])[2].runs.map((r) => r.state), [S.DONE, S.SKIPPED]);
  loop.rounds = [];
  out = out.filter((e) => !String(e.attributes.task_id).startsWith('c3#'));
  assert.equal(callsAt(buildScripts(out).scripts[0])[2].state, S.DONE);
  const end = ended(out, 'dag.execute').attributes;
  end.skipped_reasons = { c6: "dependency failed: ['c2']" };
  out = out.filter((e) => !(e.attributes.task_id === 'c6'));
  const last = callsAt(buildScripts(out).scripts[0])[5];
  assert.deepEqual([last.state, last.why], [S.SKIPPED, "dependency failed: ['c2']"]);
});

test('a script that was written again is a script of its own, and results it takes over are marked', () => {
  const first = recorded();
  const second = recorded().filter((e) => e.span_id !== 'root').map((e) => ({ ...e, span_id: `b${e.span_id}`, parent_span_id: e.parent_span_id === 'root' ? 'root' : `b${e.parent_span_id}`, timestamp: e.timestamp + 5 }));
  started(second, 'dag.execute').attributes.script.calls[0].earlier = 's1_c1';
  ended(second, 'dag.execute').attributes.reused = ['c2'];
  const { scripts } = buildScripts([...first, ...second]);
  assert.deepEqual(scripts.map((s) => s.label), ['First script', 'Written again (2)']);
  assert.deepEqual(callsAt(scripts[1]).slice(0, 2).map((c) => c.state), [S.EARLIER, S.EARLIER]);
  assert.equal(callsAt(scripts[0])[0].state, S.DONE);
});

test('a run that was cut off: nothing keeps running for ever', () => {
  const all = recorded(); const events = untilTime(all, 1000.3);
  events.push(all.find((e) => e.kind === 'trace.end'));
  assert.equal(buildScripts(events).scripts[0].over, true);
});

test('without a script that ran, the page knows why', () => {
  const span = (name, attributes, kind = 'span.end') => ({ span_id: name, parent_span_id: 'root', kind, name, timestamp: 2, attributes });
  const root = { span_id: 'root', parent_span_id: null, kind: 'trace.start', name: 'orchestrator.run', timestamp: 1, attributes: {} };
  const kind = (...more) => buildScripts([root, ...more]).note;
  assert.equal(buildScripts([]).note.kind, NOTE.NONE);
  assert.equal(kind().kind, NOTE.NONE);
  assert.equal(kind(span('planner.script', {}, 'span.start')).kind, NOTE.WRITING);
  const json = kind(span('planner.script_plan', { outcome: 'fallback', fallback_reason: 'not_supported', fallback_detail: 'a loop' }), span('planner.script', { script: 'x = 1\ny = 2' }));
  assert.deepEqual([json.kind, json.reason, json.lines], [NOTE.JSON, 'not supported: a loop', ['x = 1', 'y = 2']]);
  const plan = span('planner.create_plan_internal', { plan: { metadata: { script: { text: 'x = 1' } } } });
  assert.equal(kind(plan).kind, NOTE.WRITTEN);
  assert.equal(kind(plan, span('dag.execute', { tasks: [] })).kind, NOTE.NO_PLACES);   // a trace from before
});

test('colours: nothing of the text is lost, and a text over several lines stays one', () => {
  const lines = ['@every("day")', 'x = """a # no comment', 'if 1"""; y = 2.5  # é', 's = f"it\'s {x}" + \'for\'', '', 'form = n1'];
  const pieces = colorLines(lines);
  assert.deepEqual(pieces.map((p) => p.map((q) => q.text).join('')), lines);
  const kinds = (i) => pieces[i].filter((p) => p.kind).map((p) => [p.kind, p.text]);
  assert.deepEqual(kinds(0), [['decorator', '@every'], ['string', '"day"']]);
  assert.deepEqual(kinds(1), [['string', '"""'], ['string', 'a # no comment']]);
  assert.deepEqual(kinds(2), [['string', 'if 1"""'], ['number', '2.5'], ['comment', '# é']]);
  assert.deepEqual(kinds(3), [['string', 'f"it\'s {x}"'], ['string', "'for'"]]);
  assert.deepEqual(kinds(5), []);
});

test('the names of calls are found in a line; one that moved is left out', () => {
  const line = 'a.b(c.d(1))'; const call = (id, name, column) => ({ id, name, column, endColumn: column + name.length });
  const parts = withCalls(line, colorLines([line])[0], [call('c2', 'a.b', 0), call('c1', 'c.d', 4), call('c3', 'c.d', 4), call('c9', 'x.y', 2)]);
  assert.equal(parts.map((p) => p.text).join(''), line);
  assert.deepEqual(parts.filter((p) => p.ids).map((p) => [p.text, p.ids]), [['a.b', ['c2']], ['c.d', ['c1', 'c3']]]);
});

test('every state has a chip', () => { for (const s of Object.values(CALL_STATE)) assert.ok(STATE_CHIP[s], s); });
