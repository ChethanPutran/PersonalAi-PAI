// quiet_views_model.js: the pure helpers behind the quiet look of Traces, trace detail, Raw JSON and Tasks (PAI-FE-011 phase 8, A1).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { fmtDayTime, filterTraces, traceSubline, traceDevice, stepSummary, traceHeadline, statusTile, jsonLineTokens, textStats } from '../../../src/pai/api/admin/static/js/quiet_views_model.js';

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
  // Channel and device, as the board shows them; a deleted device falls back to the start of its id.
  assert.equal(traceSubline({ trace_id: 'req_1', channel: 'chat', device_id: 'd1', device_name: 'Desk Linux' }), 'req_1 · chat · Desk Linux');
  assert.equal(traceSubline({ trace_id: 'req_2', channel: 'voice', mode: 'voice', device_id: '0123456789ab' }), 'req_2 · voice · 01234567');
  assert.equal(traceDevice({ device_id: '' }), '');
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

test('tasks and tool calls: one row per task with the call that ran it, then calls no task owns', async () => {
  const { taskToolRows, taskToolHeadline, shortValue } = await import('../../../src/pai/api/admin/static/js/quiet_views_model.js');
  const ov = {
    tasks: [{ label: 'Plan', tasks: [
      { traceId: 'r', id: 'task_1', capability: 'files.list', status: 'completed', nodeId: 'n1', durationMs: 140, error: null },
      { traceId: 'r', id: 'task_2', capability: 'data.select', status: 'completed', nodeId: null, durationMs: 3, error: null },
      { traceId: 'r', id: 'task_3', capability: 'transfer.send', status: 'not run', nodeId: null, durationMs: null, error: null, tainted: true },
    ] }],
    tools: [
      { traceId: 'r', nodeId: 'n1', anchorNodeId: 'a1', taskId: null, capability: 'files.list', deviceId: 'dev1', input: { path: '~/Reports' }, output: { entries: [1, 2] }, status: 'completed', durationMs: 142, error: null },
      { traceId: 'r', nodeId: 'n2', anchorNodeId: 'a2', taskId: 'task_2', capability: 'data.select', deviceId: null, input: { first: 1 }, output: 'Q4.pdf', status: 'completed', durationMs: 3, error: null },
      { traceId: 'agent', nodeId: 'n9', anchorNodeId: 'a9', taskId: null, capability: 'web.search', deviceId: null, input: 'q', output: null, status: 'failed', durationMs: 9, error: 'timeout', via: 'agent run' },
    ],
    totals: { stages: 0, replans: 1 },
  };
  const rows = taskToolRows(ov);
  assert.deepEqual(rows.map((r) => [r.step, r.capability, r.deviceId, r.status]), [
    ['task_1', 'files.list', 'dev1', 'completed'],
    ['task_2', 'data.select', null, 'completed'],
    ['task_3', 'transfer.send', null, 'not run'],
    [null, 'web.search', null, 'failed'],
  ]);
  assert.equal(rows[0].durationMs, 142);   // the call's own time wins over the task's
  assert.equal(rows[2].tainted, true);
  assert.equal(rows[3].group, 'agent run');
  assert.equal(taskToolHeadline(ov.totals), 'Plan versus what happened · stage 1 · 1 replan');
  assert.equal(taskToolHeadline({ stages: 1, replans: 0 }), 'Plan versus what happened · 2 stages · no replan');
  assert.equal(shortValue({ path: '~/Reports', sort: 'modified', opts: { a: 1 }, list: [1, 2] }), 'path: ~/Reports, sort: modified, opts: {…}, list: [2]');
  assert.equal(shortValue([1, 2, 3]), '3 items');
  assert.equal(shortValue(null), '—');
  assert.equal(shortValue('x'.repeat(80)).length, 60);
});
