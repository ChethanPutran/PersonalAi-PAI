import test from 'node:test';
import assert from 'node:assert/strict';

import { installFakeDom } from './fake_svg_dom.mjs';

installFakeDom();
const { nodeCard, arrowDefs, fitChars } = await import('../../../src/pai/api/admin/static/js/graph_node.js');
const { NODE_W, NODE_H } = await import('../../../src/pai/api/admin/static/js/layout.js');

test('a node card is two lines: name and time, then what it ran on and its status', () => {
  const c = nodeCard({ title: 'task_3 transfer.send', sub: 'to Pixel 8', status: 'failed', duration: '1.2 s' });
  assert.equal(c.parts.length, 6);
  assert.equal(c.card.getAttribute('width'), String(NODE_W)); assert.equal(c.card.getAttribute('height'), String(NODE_H));
  assert.equal(c.title.getAttribute('y'), c.dur.getAttribute('y'), 'name and time share the first line');
  assert.equal(c.sub.getAttribute('y'), c.status.getAttribute('y'), 'device and status share the second line');
  assert.ok(Number(c.sub.getAttribute('y')) > Number(c.title.getAttribute('y')));
  assert.equal(c.status.textContent, 'failed'); assert.equal(c.dur.textContent, '1.2 s');
});

test('long text is cut to leave room for the right-aligned text on its line', () => {
  const long = 'a-very-long-step-name-that-never-fits-in-a-card';
  const alone = nodeCard({ title: long }).title.textContent;
  const withTime = nodeCard({ title: long, duration: '2 min 14 s' }).title.textContent;
  assert.ok(alone.endsWith('…') && withTime.endsWith('…'));
  assert.ok(withTime.length < alone.length, 'a time on the line leaves less room for the name');
  assert.ok(fitChars('', 7) > fitChars('completed', 7));
  assert.ok(fitChars('x'.repeat(200), 7) >= 6, 'never fewer than a few characters');
});

test('arrowheads: one for every edge and one for the path to a failure', () => {
  const ids = arrowDefs().children.map((m) => m.getAttribute('id'));
  assert.deepEqual(ids, ['dag-arrow', 'dag-arrow-hot']);
});
