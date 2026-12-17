// quiet_views_model.js: the pure helpers behind the quiet look of Traces, trace detail, Raw JSON and Tasks (PAI-FE-011 phase 8, A1).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { fmtDayTime, filterTraces, traceSubline, stepSummary, traceHeadline, statusTile, jsonLineTokens, textStats } from '../../../src/pai/api/admin/static/js/quiet_views_model.js';

const now = new Date(2026, 11, 17, 21, 30);

test('day and time: today, yesterday, then the date', () => {
  assert.equal(fmtDayTime(new Date(2026, 11, 17, 9, 5), now), 'Today 09:05');
  assert.equal(fmtDayTime(new Date(2026, 11, 16, 21, 30).toISOString(), now), 'Yesterday 21:30');
  assert.equal(fmtDayTime(new Date(2026, 11, 12, 8, 0), now), '12 Dec 08:00');
  assert.equal(fmtDayTime(new Date(2026, 11, 17, 6, 0).getTime() / 1000, now), 'Today 06:00');   // epoch seconds (trace summaries)
  assert.equal(fmtDayTime(null, now), '—');
  assert.equal(fmtDayTime('not a date', now), '—');
});

test('trace search matches goal, name, id and user, case ignored', () => {
  const ts = [{ trace_id: 'a1', goal: 'Send the report', user_id: 'sam' }, { trace_id: 'b2', name: 'agent.run', user_id: 'alex' }];
  assert.equal(filterTraces(ts, '').length, 2);
  assert.deepEqual(filterTraces(ts, 'REPORT').map((t) => t.trace_id), ['a1']);
  assert.deepEqual(filterTraces(ts, 'agent').map((t) => t.trace_id), ['b2']);
  assert.deepEqual(filterTraces(ts, 'alex').map((t) => t.trace_id), ['b2']);
  assert.equal(filterTraces(ts, 'nothing').length, 0);
});

test('sub line, steps and headline leave out what is unknown', () => {
  assert.equal(traceSubline({ trace_id: 'x', mode: 'voice' }), 'x · voice');
  assert.equal(traceSubline({ trace_id: 'x', mode: '' }), 'x');
  const rows = [{ status: 'completed' }, { status: 'completed' }, { status: 'failed' }, { status: 'not run' }];
  assert.equal(stepSummary(rows), '2 done · 1 failed · 1 other');
  assert.equal(stepSummary([]), '—');
  assert.equal(traceHeadline({ status: 'failed', user_id: 'sam' }, rows, 'Today 21:14'), 'Failed at step 3 of 4 · sam · Today 21:14');
  assert.equal(traceHeadline({ status: 'completed', mode: 'voice' }, null, ''), 'Completed · by voice');
});

test('status tile tone and icon', () => {
  assert.deepEqual(statusTile('failed'), { tone: 'red', ic: 'xcircle' });
  assert.deepEqual(statusTile('running'), { tone: 'blue', ic: 'play' });
  assert.deepEqual(statusTile('completed'), { tone: 'green', ic: 'check' });
  assert.deepEqual(statusTile('cancelled'), { tone: 'gray', ic: 'stop' });
});

test('JSON line tokens colour keys and values and join back to the line', () => {
  const line = '    "uptime_seconds": 274512, "ok": true, "name": "Desk \\"Linux\\"", "x": null, "f": -1.5e3';
  const toks = jsonLineTokens(line);
  assert.equal(toks.map((t) => t.v).join(''), line);
  assert.deepEqual(toks.filter((t) => t.t === 'key').map((t) => t.v), ['"uptime_seconds"', '"ok"', '"name"', '"x"', '"f"']);
  assert.deepEqual(toks.filter((t) => t.t === 'num').map((t) => t.v), ['274512', '-1.5e3']);
  assert.deepEqual(toks.filter((t) => t.t === 'lit').map((t) => t.v), ['true', 'null']);
  assert.deepEqual(toks.filter((t) => t.t === 'str').map((t) => t.v), ['"Desk \\"Linux\\""']);
  assert.deepEqual(jsonLineTokens('  ],'), [{ t: 'space', v: '  ' }, { t: 'punct', v: ']' }, { t: 'punct', v: ',' }]);
});

test('text stats: lines and size', () => {
  assert.equal(textStats(''), '');
  assert.equal(textStats('{\n}'), '2 lines · 3 B');
  assert.equal(textStats('x'.repeat(2048)), '1 line · 2.0 KB');
});
