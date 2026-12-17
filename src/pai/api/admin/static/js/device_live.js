// Live figures for the device that is open on the admin Devices page (PAI-DEV-021 live view). Each heartbeat that
// carries figures is pushed on the admin event stream as `device.resources` (throttled per device on the server); if
// none arrives for a poll interval, the newest sample is fetched instead. Nothing runs while the page is hidden, and
// stop() removes every listener and timer, so opening device after device never piles them up.
// DOM-free apart from the injected `doc` / `bus`, so it is unit-tested (tests/admin/js/device_live.test.mjs).

export const LIVE_EVENT = 'device.resources';
export const POLL_MS = 20000;

/**
 * @param {object} o
 * @param {string} o.deviceId
 * @param {EventTarget} o.bus           the admin page's event bus ('event' carries {event, data}; 'reconnected')
 * @param {() => Promise<{sharing: boolean, latest: object|null}>} o.poll   fetch the newest sample
 * @param {(latest: object) => void} o.onSample
 * @param {(state: 'live'|'paused'|'off', lastAt: number|null) => void} [o.onState]
 * @param {object|null} [o.initial]   the sample the page loaded with
 * @param {{hidden: boolean, addEventListener: Function, removeEventListener: Function}} [o.doc]
 * @param {{setInterval: Function, clearInterval: Function, now: () => number}} [o.clock]
 */
export function createLiveFeed({ deviceId, bus, poll, onSample, onState = () => {}, initial = null, doc = globalThis.document, clock = globalThis, intervalMs = POLL_MS }) {
  const now = () => (clock.now ? clock.now() : Date.now());
  let timer = null;
  let stopped = false;
  let lastEventAt = 0;
  // The sample already on screen: its time shows at once, and the same sample arriving again is not redrawn.
  let lastAt = initial?.received_at ? Date.parse(initial.received_at) : null;
  let lastSeen = initial?.received_at || null;               // received_at of the newest sample handed on (the same sample twice is ignored)
  let state = 'live';

  const emit = () => onState(state, lastAt);
  const take = (latest) => {
    if (stopped || state === 'paused' || !latest) return;
    if (latest.received_at && latest.received_at === lastSeen) return;
    lastSeen = latest.received_at || null;
    lastAt = now();
    onSample(latest);
    emit();
  };
  const onEvent = (e) => {
    const d = e?.detail;
    if (stopped || state === 'paused' || !d || d.event !== LIVE_EVENT || !d.data || d.data.device_id !== deviceId) return;
    lastEventAt = now();
    take(d.data.latest);
  };
  const tick = async () => {
    if (stopped || state === 'paused') return;
    if (lastEventAt && now() - lastEventAt < intervalMs) return;   // the stream is delivering: no need to ask
    try {
      const x = await poll();
      if (stopped) return;
      if (x && x.sharing === false) { state = 'off'; emit(); return; }
      if (state === 'off') { state = 'live'; emit(); }
      take(x && x.latest);
    } catch { /* a failed poll is retried at the next tick; the figures on screen stay as they were */ }
  };
  const startTimer = () => { if (timer === null) timer = clock.setInterval(tick, intervalMs); };
  const stopTimer = () => { if (timer !== null) { clock.clearInterval(timer); timer = null; } };
  const onVisibility = () => {
    if (stopped) return;
    if (doc && doc.hidden) { state = 'paused'; stopTimer(); emit(); return; }
    state = 'live'; emit(); startTimer(); tick();
  };
  const onReconnected = () => { lastEventAt = 0; tick(); };

  bus.addEventListener('event', onEvent);
  bus.addEventListener('reconnected', onReconnected);
  doc?.addEventListener?.('visibilitychange', onVisibility);
  if (doc && doc.hidden) { state = 'paused'; emit(); } else { emit(); startTimer(); }

  return {
    get state() { return state; },
    get active() { return !stopped; },
    stop() {
      if (stopped) return;
      stopped = true;
      stopTimer();
      bus.removeEventListener('event', onEvent);
      bus.removeEventListener('reconnected', onReconnected);
      doc?.removeEventListener?.('visibilitychange', onVisibility);
    },
  };
}
