import test from 'node:test';
import assert from 'node:assert/strict';
import { retrievalRows, guardRows, promptRows, highlightRows, retrievalSummary, repeatRows, repeatSummary } from '../../../src/pai/api/admin/static/js/span_highlights.js';

const RET = { retrieval: 'ranked', retrieval_by: 'keywords', retrieval_shown: 32, retrieval_of: 93, retrieval_tokens_full: 9044,
  retrieval_tokens_shown: 3372, retrieval_tokens_saved: 5672, retrieval_saved_pct: 62.7, retrieval_select_ms: 3.5 };

test('retrieval rows show who decided, what was shown and the tokens saved', () => {
  const rows = Object.fromEntries(retrievalRows(RET).map(([k, v, t]) => [k, [v, t]]));
  assert.match(rows['Capability retrieval'][0], /ranked · decided by keywords/);
  assert.equal(rows['Capabilities shown'][0], '32 of 93');
  assert.match(rows['Tokens saved'][0], /62\.7%/); assert.equal(rows['Tokens saved'][1], 'good');
});

test('no retrieval attributes means no rows; a full re-plan shows zero saved without the good tone', () => {
  assert.deepEqual(retrievalRows({}), []);
  const rows = retrievalRows({ retrieval: 'full_replan', retrieval_by: 'none', retrieval_tokens_full: 100, retrieval_tokens_shown: 100, retrieval_tokens_saved: 0, retrieval_saved_pct: 0 });
  assert.equal(rows[0][1], 'full_replan'); assert.equal(rows.find((r) => r[0] === 'Tokens saved')[2], '');
});

test('guard rows appear only for findings', () => {
  assert.deepEqual(guardRows({ 'guard.request.safe': true, 'guard.request.boundary_escapes': 0 }), []);
  const rows = guardRows({ 'guard.request.safe': false, 'guard.request.injection_tags': ['role_injection:history_block'], 'guard.response.secrets_redacted': 2 });
  assert.equal(rows.length, 2); assert.match(rows[0][1], /role_injection:history_block/); assert.equal(rows[0][2], 'warn');
});

test('prompt rows give id, version and the biggest parts first', () => {
  const rows = promptRows({ 'prompt.id': 'planning.goal_decomposition', 'prompt.version': 'v1.2.6', 'prompt.sha256': '948f058cff4f', prompt_tokens_estimate: { capabilities: 9000, history: 270 } });
  assert.match(rows[0][1], /v1\.2\.6 · 948f058c/); assert.match(rows[1][1], /capabilities .*history/);
});

test('highlightRows combines by span name and tolerates missing nodes', () => {
  assert.deepEqual(highlightRows(null), []);
  const rows = highlightRows({ name: 'orchestrator.chat_reply', attributes: { prior_result_count: 1, first_token_ms_since_request: 700 } });
  assert.deepEqual(rows.map((r) => r[0]), ['Step results given to the reply', 'First token after request']);
});

test('retrievalSummary rolls up the planner spans of one trace', () => {
  const end = (a) => ({ kind: 'span.end', name: 'decomposer.decompose', attributes: a });
  assert.equal(retrievalSummary([{ kind: 'span.end', name: 'x', attributes: {} }]), null);
  const s = retrievalSummary([end(RET), end({ ...RET, retrieval: 'full_replan', retrieval_by: 'none', retrieval_tokens_saved: 0 })]);
  assert.equal(s.saved, 5672); assert.equal(s.replans, 1); assert.equal(s.by, 'keywords');
});

test('shown capabilities are grouped by family and the left-out families are named', async () => {
  const { shownGroups } = await import('../../../src/pai/api/admin/static/js/span_highlights.js');
  const a = { ...RET, retrieval_shown_ids: ['research.search_papers', 'chat.reply', 'research.search_scholar'], retrieval_hidden_families: ['camera', 'files'] };
  assert.deepEqual(shownGroups(a), [{ family: 'chat', ids: ['chat.reply'] }, { family: 'research', ids: ['research.search_papers', 'research.search_scholar'] }]);
  const rows = Object.fromEntries(retrievalRows(a).map(([k, v]) => [k, v]));
  assert.equal(rows['Families shown'], 'chat (1), research (2)'); assert.equal(rows['Families left out'], 'camera, files');
  assert.deepEqual(shownGroups({}), []);
});

test('a repeated large value shows as a warning row naming the span that already has it', () => {
  const a = { trace_warnings: [{ code: 'repeated_value', key: 'tasks', bytes: 6998, first_seen_in: { span: 'orchestrator.execute_plan' } }] };
  assert.deepEqual(repeatRows(a), [['Repeated data', 'tasks (6.8 KB) is also in orchestrator.execute_plan', 'warn']]);
  assert.deepEqual(highlightRows({ name: 'x', attributes: a }).filter((r) => r[0] === 'Repeated data').length, 1);
  assert.deepEqual(repeatRows({}), []); assert.deepEqual(repeatRows({ trace_warnings: [{ code: 'other' }] }), []);
});

test('the trace total comes from trace.end and is null when nothing repeated', () => {
  assert.deepEqual(repeatSummary([{ kind: 'trace.end', attributes: { repeated_value_count: 3, repeated_bytes: 12000 } }]), { count: 3, bytes: 12000 });
  assert.equal(repeatSummary([{ kind: 'trace.end', attributes: { status: 'completed' } }]), null);
  assert.equal(repeatSummary([]), null);
});

test('a search of the hidden tools says who asked and what it found', () => {
  const rows = retrievalRows({ tool_search_by: 'code', tool_search_found: ['device.info'], tool_search_of: 12 });
  assert.deepEqual(rows, [['Found by search', 'device.info (asked by code, 12 hidden)']]);
});
