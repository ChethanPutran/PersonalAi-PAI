import test from 'node:test';
import assert from 'node:assert/strict';
import { every } from '../../../src/pai/api/admin/static/js/poll.js';

const fakeDoc = () => { const l = {}; return { hidden: false, addEventListener: (t, f) => { l[t] = f; }, removeEventListener: (t) => { delete l[t]; }, fire: (t) => l[t]?.(), l }; };
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

test('polls on the interval and stops', async () => {
  const doc = fakeDoc(); let n = 0;
  const p = every(() => { n++; }, 10, doc);
  for (const end = Date.now() + 5000; n < 3 && Date.now() < end;) await wait(5);  // a busy machine ticks late
  p.stop();
  const after = n; await wait(30);
  assert.ok(after >= 3); assert.equal(n, after); assert.deepEqual(Object.keys(doc.l), []);
});

test('does not poll while the tab is hidden and polls once when it is shown again', async () => {
  const doc = fakeDoc(); let n = 0; doc.hidden = true;
  const p = every(() => { n++; }, 10, doc);
  await wait(50); assert.equal(n, 0);
  doc.hidden = false; doc.fire('visibilitychange'); await wait(5);
  assert.ok(n >= 1); p.stop();
});

test('a slow call is not started again while it is still running', async () => {
  const doc = fakeDoc(); let started = 0;
  const p = every(async () => { started++; await wait(60); }, 10, doc);
  await wait(40); p.stop();
  assert.equal(started, 1);
});
