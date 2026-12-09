// One way to poll: call `fn` every `ms`, but not while the tab is hidden, and once right away when it becomes visible
// again. Every page timer goes through here so a background tab does not keep hitting the API.

/** Returns { stop() }. `fn` may be async; a call still running is not started again (no pile-up on a slow server). */
export function every(fn, ms, doc = globalThis.document) {
  let running = false;
  const run = async () => {
    if (running || doc?.hidden) return;
    running = true;
    try { await fn(); } finally { running = false; }
  };
  const timer = setInterval(run, ms);
  const onVisible = () => { if (!doc.hidden) run(); };
  doc?.addEventListener?.('visibilitychange', onVisible);
  return { stop() { clearInterval(timer); doc?.removeEventListener?.('visibilitychange', onVisible); }, now: run };
}
