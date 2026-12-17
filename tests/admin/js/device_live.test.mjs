// Live figures of the open device (PAI-DEV-021 live view): events, the polling fallback, pausing while hidden, and that
// stop() leaves no listener or timer behind.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createLiveFeed, LIVE_EVENT } from '../../../src/pai/api/admin/static/js/device_live.js';

class Doc extends EventTarget { hidden = false; }
function counting(target) {
  const n = { add: 0, remove: 0 };
  const a = target.addEventListener.bind(target), r = target.removeEventListener.bind(target);
  target.addEventListener = (...x) => { n.add += 1; a(...x); };
  target.removeEventListener = (...x) => { n.remove += 1; r(...x); };
  return n;
}
function fakeClock() {
  const c = { t: 1000, timers: new Map(), next: 1 };
  c.now = () => c.t;
  c.setInterval = (fn, ms) => { const id = c.next++; c.timers.set(id, { fn, ms }); return id; };
  c.clearInterval = (id) => { c.timers.delete(id); };
  c.fire = async () => { for (const { fn } of [...c.timers.values()]) await fn(); };
  return c;
}
const ev = (device_id, at) => new CustomEvent('event', { detail: { event: LIVE_EVENT, data: { device_id, latest: { received_at: at } } } });

function setup(extra = {}) {
  const bus = new EventTarget(), doc = new Doc(), clock = fakeClock();
  const busN = counting(bus), docN = counting(doc);
  const samples = [], states = [];
  let polls = 0;
  const poll = extra.poll || (async () => { polls += 1; return { sharing: true, latest: { received_at: `p${polls}` } }; });
  const feed = createLiveFeed({ deviceId: 'd1', bus, doc, clock, poll, onSample: (l) => samples.push(l.received_at), onState: (s) => states.push(s), intervalMs: 20000, ...extra });
  return { bus, doc, clock, busN, docN, samples, states, feed, polls: () => polls };
}

test('an event for this device updates the figures; other devices and other events do not', () => {
  const k = setup();
  k.bus.dispatchEvent(ev('d1', 't1'));
  k.bus.dispatchEvent(ev('d2', 't2'));
  k.bus.dispatchEvent(new CustomEvent('event', { detail: { event: 'device.status', data: { device_id: 'd1' } } }));
  k.bus.dispatchEvent(ev('d1', 't1'));                     // the same sample twice
  assert.deepEqual(k.samples, ['t1']);
  k.feed.stop();
});

test('it polls only when no event came for an interval', async () => {
  const k = setup();
  k.bus.dispatchEvent(ev('d1', 't1'));
  k.clock.t += 5000;
  await k.clock.fire();
  assert.equal(k.polls(), 0);
  k.clock.t += 20000;
  await k.clock.fire();
  assert.equal(k.polls(), 1);
  assert.deepEqual(k.samples, ['t1', 'p1']);
  k.feed.stop();
});

test('hidden page: paused, no timer, events ignored; visible again: live and asks at once', async () => {
  const k = setup();
  k.doc.hidden = true; k.doc.dispatchEvent(new Event('visibilitychange'));
  assert.equal(k.feed.state, 'paused');
  assert.equal(k.clock.timers.size, 0);
  k.bus.dispatchEvent(ev('d1', 't9'));
  assert.deepEqual(k.samples, []);
  k.doc.hidden = false; k.doc.dispatchEvent(new Event('visibilitychange'));
  await new Promise((r) => setImmediate(r));
  assert.equal(k.feed.state, 'live');
  assert.equal(k.clock.timers.size, 1);
  assert.equal(k.polls(), 1);
  assert.deepEqual(k.states.slice(-2), ['live', 'live']);
  k.feed.stop();
});

test('sharing turned off: state off and no figures', async () => {
  const k = setup({ poll: async () => ({ sharing: false, latest: null }) });
  await k.clock.fire();
  assert.equal(k.feed.state, 'off');
  assert.deepEqual(k.samples, []);
  k.feed.stop();
});

test('stop() removes every listener and the timer; opening device after device does not pile them up', () => {
  const bus = new EventTarget(), doc = new Doc(), clock = fakeClock();
  const busN = counting(bus), docN = counting(doc);
  for (let i = 0; i < 25; i += 1) {
    const f = createLiveFeed({ deviceId: `d${i}`, bus, doc, clock, poll: async () => null, onSample: () => {} });
    f.stop(); f.stop();
  }
  assert.equal(busN.add, busN.remove);
  assert.equal(docN.add, docN.remove);
  assert.equal(clock.timers.size, 0);
});

test('the sample the page loaded with is not drawn again, and its time shows at once', () => {
  const states = [];
  const bus = new EventTarget(), doc = new Doc(), clock = fakeClock();
  const got = [];
  const f = createLiveFeed({ deviceId: 'd1', bus, doc, clock, initial: { received_at: '2026-12-17T10:00:00Z' }, poll: async () => null,
    onSample: (l) => got.push(l), onState: (s, at) => states.push([s, at]) });
  assert.deepEqual(states[0], ['live', Date.parse('2026-12-17T10:00:00Z')]);
  bus.dispatchEvent(ev('d1', '2026-12-17T10:00:00Z'));
  assert.equal(got.length, 0);
  f.stop();
});
