/* Finishing a chat whose reply stream went dead (ISS-0496).

   A connection can die without closing (sleep, a changed network): nothing more arrives, no error is raised, and the
   chat showed its last step for ever although the server had finished. The server sends a keep-alive every 15 s, so
   silence means a dead connection. The reply is then read from the saved chat, which only reads: closing the
   stream would stop a request that still runs, and sending it again could run it twice. */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.PAIReplyRecovery = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  const SILENT_MS = 40000, POLL_MS = 5000;
  const GIVE_UP_MS = 15 * 60000; // the server ends a request after 10 minutes

  /* The saved answer to the newest message with these words, or null while it has none. */
  function storedReply(messages, text) {
    const list = messages || [], want = String(text).trim();
    for (let i = list.length - 1; i >= 0; i--) {
      if (list[i].role !== "user" || String(list[i].content).trim() !== want) continue;
      const next = list[i + 1];
      return next && next.role === "assistant" ? next : null;
    }
    return null;
  }

  /* `load()` gives the saved messages; `onReply(message)` or `onGiveUp()` is called once. `alive()` on every byte. */
  function watch(o) {
    const now = o.now || Date.now;
    let heard = now(), polled = -Infinity, asking = false, over = false;
    async function tick() {
      const t = now(), quiet = t - heard;
      if (over || asking || quiet < SILENT_MS || t - polled < POLL_MS) return;
      if (quiet > GIVE_UP_MS) { stop(); o.onGiveUp(); return; }
      polled = t; asking = true;
      let found = null;
      try { found = storedReply(await o.load(), o.text); } catch { /* still offline: ask again */ }
      asking = false;
      if (found && !over) { stop(); o.onReply(found); }
    }
    const timer = o.manual ? null : setInterval(tick, 1000);
    function stop() { over = true; if (timer !== null) clearInterval(timer); }
    return { alive() { heard = now(); }, stop, tick };
  }
  return { storedReply, watch, SILENT_MS, GIVE_UP_MS };
});
