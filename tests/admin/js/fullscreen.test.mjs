import test from 'node:test';
import assert from 'node:assert/strict';
import { isFullscreen, enterFullscreen, exitFullscreen, toggleFullscreen } from '../../../src/pai/api/admin/static/js/fullscreen.js';

const classList = () => { const set = new Set(); return { add: (c) => set.add(c), remove: (c) => set.delete(c), contains: (c) => set.has(c) }; };
const fakeDoc = () => { const l = {}; return { fullscreenElement: null, listeners: l,
  addEventListener: (t, f) => { (l[t] ||= []).push(f); }, removeEventListener: (t, f) => { l[t] = (l[t] || []).filter((x) => x !== f); },
  exitFullscreen: async function () { this.fullscreenElement = null; } }; };

test('uses the Fullscreen API when it is there and leaves it through exitFullscreen', async () => {
  const doc = fakeDoc(); const seen = [];
  const el = { classList: classList(), requestFullscreen: async () => { doc.fullscreenElement = el; } };
  assert.equal(await enterFullscreen(el, (on) => seen.push(on), doc), 'api');
  assert.equal(isFullscreen(el, doc), true);
  await exitFullscreen(el, doc);
  assert.equal(isFullscreen(el, doc), false);
  assert.deepEqual(seen, [true]);                     // leaving through the API is reported by the real `fullscreenchange` event
});

test('falls back to a fixed window layout when the API is missing or refused, and Escape leaves it', async () => {
  for (const request of [undefined, async () => { throw new Error('denied'); }]) {
    const doc = fakeDoc(); const seen = [];
    const el = { classList: classList(), requestFullscreen: request };
    assert.equal(await enterFullscreen(el, (on) => seen.push(on), doc), 'fallback');
    assert.ok(el.classList.contains('is-fullscreen')); assert.equal(isFullscreen(el, doc), true);
    let prevented = false;
    doc.listeners.keydown[0]({ key: 'Enter', preventDefault: () => { prevented = true; } });
    assert.equal(isFullscreen(el, doc), true); assert.equal(prevented, false);          // other keys do nothing
    doc.listeners.keydown[0]({ key: 'Escape', preventDefault: () => { prevented = true; } });
    assert.equal(isFullscreen(el, doc), false); assert.equal(prevented, true);
    assert.equal(doc.listeners.keydown.length, 0); assert.deepEqual(seen, [true, false]);
  }
});

test('toggle enters and then leaves; entering twice does nothing', async () => {
  const doc = fakeDoc(); const el = { classList: classList() };                         // no API: fallback
  await toggleFullscreen(el, () => {}, doc); assert.equal(isFullscreen(el, doc), true);
  await enterFullscreen(el, () => {}, doc); assert.equal(doc.listeners.keydown.length, 1);
  await toggleFullscreen(el, () => {}, doc); assert.equal(isFullscreen(el, doc), false);
  assert.equal(isFullscreen(null, doc), false);
});
