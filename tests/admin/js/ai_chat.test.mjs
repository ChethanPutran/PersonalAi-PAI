import test from 'node:test';
import assert from 'node:assert/strict';
import { initialState, begin, reduce, finish, historyFor, stepLabel, parseBlocks, inline, suggestions } from '../../../src/pai/api/admin/static/js/ai_chat.js';

test('a question adds the user turn and an empty assistant turn that steps, results and the answer fill in', () => {
  let s = begin(initialState(), 'why?');
  assert.equal(s.busy, true); assert.equal(s.messages.length, 2);
  s = reduce(s, 'step', { tool: 'trace_steps', args: { trace_id: 'abcdef123456' }, thought: 'look' });
  s = reduce(s, 'result', { tool: 'trace_steps', ok: true, chars: 900 });
  assert.equal(s.messages[1].steps[0].ok, true); assert.equal(s.messages[1].steps[0].chars, 900); assert.equal(s.busy, true);
  s = reduce(s, 'answer', { text: 'Because **X**.' });
  assert.equal(s.messages[1].text, 'Because **X**.'); assert.equal(s.messages[1].status, 'done'); assert.equal(s.busy, false);
});

test('an error ends the turn and a stream that ends without an answer is an error, not a hang', () => {
  let s = reduce(begin(initialState(), 'q'), 'error', { message: 'The model could not be reached' });
  assert.equal(s.messages[1].status, 'error'); assert.equal(s.busy, false);
  s = finish(begin(initialState(), 'q')); assert.equal(s.messages[1].status, 'error'); assert.match(s.messages[1].text, /No answer/);
  const done = reduce(begin(initialState(), 'q'), 'answer', { text: 'ok' }); assert.equal(finish(done).messages[1].text, 'ok');
});

test('history is finished turns only, alternates roles, and is bounded', () => {
  let s = initialState();
  for (let i = 0; i < 8; i++) s = reduce(begin(s, `q${i}`), 'answer', { text: `a${i}` });
  s = reduce(begin(s, 'bad'), 'error', { message: 'x' });
  const h = historyFor(s.messages);
  assert.equal(h.length, 10); assert.deepEqual(h.slice(-2), [{ role: 'user', content: 'q7' }, { role: 'assistant', content: 'a7' }]);
  assert.ok(!h.some((m) => m.content === 'bad')); assert.deepEqual(historyFor([]), []);
});

test('step labels are plain words and unknown tools still read', () => {
  assert.equal(stepLabel({ tool: 'trace_steps', args: { trace_id: 'abcdef123456' } }), 'Read the steps of request abcdef12');
  assert.equal(stepLabel({ tool: 'devices', args: {} }), 'Looked at the devices and their plugins');
  assert.equal(stepLabel({ tool: 'new_tool', args: {} }), 'Called new_tool');
  assert.ok(suggestions('t')[0].includes('this')); assert.ok(!suggestions(null)[0].includes('this '));
});

test('markdown becomes data: paragraphs, lists, fences, headings, bold and code; markup in text stays text', () => {
  const b = parseBlocks('## Cause\nThe **folder** is `allowedPaths`.\n\n- one\n- two with `x`\n\n```\nline1\nline2\n```\n<script>alert(1)</script>');
  assert.deepEqual(b.map((x) => x.type), ['h', 'p', 'ul', 'code', 'p']);
  assert.deepEqual(b[1].spans, [{ t: 'text', v: 'The ' }, { t: 'b', v: 'folder' }, { t: 'text', v: ' is ' }, { t: 'code', v: 'allowedPaths' }, { t: 'text', v: '.' }]);
  assert.equal(b[2].items.length, 2); assert.equal(b[3].text, 'line1\nline2');
  assert.deepEqual(b[4].spans, [{ t: 'text', v: '<script>alert(1)</script>' }]);       // plain text; the view uses textContent
  assert.deepEqual(parseBlocks(''), []); assert.deepEqual(inline('a'), [{ t: 'text', v: 'a' }]);
});

test('an answer keeps its code references, and a reference reads as path:line', async () => {
  const { refLabel } = await import('../../../src/pai/api/admin/static/js/ai_chat.js');
  const s = reduce(begin(initialState(), 'q'), 'answer', { text: 'x', refs: [{ path: 'a/b.py', line: 3 }, { path: 'c.md', line: null }] });
  assert.deepEqual(s.messages[1].refs.map(refLabel), ['a/b.py:3', 'c.md']);
  assert.deepEqual(reduce(begin(initialState(), 'q'), 'answer', { text: 'x' }).messages[1].refs, []);
});

test('the conversation survives a reload: saved without unfinished turns, restored as it was, bad data gives a fresh chat', async () => {
  const { snapshot, restore } = await import('../../../src/pai/api/admin/static/js/ai_chat.js');
  let s = begin(initialState(), 'why?'); s = reduce(s, 'step', { tool: 'trace_steps', args: { trace_id: 't' } });
  s = reduce(s, 'answer', { text: 'Because.', refs: [{ path: 'a.py', line: 2 }] }); s = finish(s);
  s = begin(s, 'and now?');                                        // still working: must not be saved
  const saved = JSON.parse(JSON.stringify(snapshot(s, 'tr1', true)));
  assert.equal(saved.messages.length, 2); assert.equal(saved.messages[1].text, 'Because.');
  const back = restore(JSON.stringify(saved));
  assert.equal(back.traceId, 'tr1'); assert.equal(back.open, true); assert.equal(back.state.busy, false);
  assert.equal(back.state.messages[1].refs[0].path, 'a.py'); assert.equal(back.state.messages[1].steps[0].tool, 'trace_steps');
  for (const bad of ['not json', '{"v":2}', 'null', '{"v":1,"messages":5}']) assert.equal(restore(bad).state.messages.length, 0);
});
