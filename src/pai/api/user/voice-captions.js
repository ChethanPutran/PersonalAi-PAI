/* Live captions of a web voice call (ISS-0387): both sides' words as they are said, the same rules as the app's
   VoiceCaptions (frontend/lib/services/voice/voice_captions.dart). Pure: `apply(frame)` takes one server frame of
   WS /voice/stream and returns what changed, as `{op: "put", line}` or `{op: "remove", key}`; the chat page draws
   each line as a message in the thread. A line's `key` is "<speaker>:<turn or response id>".

   - The user's line grows from transcript.partial and is settled by transcript.final.
   - Words heard while PAI is speaking are its own voice coming back through the speaker: they are shown only once
     they become a real barge-in (the state leaves "speaking").
   - PAI's line grows from assistant.text.delta, is settled by .done, and assistant.interrupted keeps only what was
     spoken. Late tokens of a closed reply are dropped.
   - Speech that never became a request (noise, an echo) is removed when the session goes idle. */
(function (root) {
  "use strict";
  function create() {
    var lines = new Map(); // key -> line
    var closed = new Set(); // response ids that are done or interrupted
    var state = "idle";

    function key(speaker, id) { return speaker + ":" + id; }
    function put(line) { lines.set(line.key, line); return { op: "put", line: Object.assign({}, line) }; }
    function dropLiveUser(except) {
      var out = [];
      lines.forEach(function (l, k) {
        if (l.speaker === "user" && l.live && k !== except) { lines.delete(k); out.push({ op: "remove", key: k }); }
      });
      return out;
    }
    function line(speaker, id, text, live, interrupted) {
      return { key: key(speaker, id), speaker: speaker, id: id, text: text, live: !!live, interrupted: !!interrupted };
    }
    function lastLiveAssistant() {
      var found = null;
      lines.forEach(function (l) { if (l.speaker === "assistant" && l.live) found = l; });
      return found;
    }

    function apply(d) {
      if (!d || typeof d.type !== "string") return [];
      var text = typeof d.text === "string" ? d.text.trim() : "";
      switch (d.type) {
        case "state":
          state = d.state || "idle";
          return state === "idle" ? dropLiveUser() : [];
        case "speech.started":
          return dropLiveUser();
        case "transcript.partial": {
          if (state === "speaking" || !text) return [];
          var cur = lines.get(key("user", d.turn_id));
          if (cur && !cur.live) return [];
          return [put(line("user", d.turn_id, text, true))];
        }
        case "transcript.final": {
          if (!text) {
            var uk = key("user", d.turn_id), u = lines.get(uk);
            if (u && u.live) { lines.delete(uk); return [{ op: "remove", key: uk }]; }
            return [];
          }
          return [put(line("user", d.turn_id, text, false))];
        }
        case "assistant.text.delta": {
          if (!d.delta || closed.has(d.response_id)) return [];
          var prev = lines.get(key("assistant", d.response_id));
          return [put(line("assistant", d.response_id, (prev ? prev.text : "") + d.delta, true))];
        }
        case "assistant.text.done": {
          closed.add(d.response_id);
          var k = key("assistant", d.response_id), p = lines.get(k);
          var settled = typeof d.text === "string" && d.text ? d.text : (p ? p.text : "");
          if (!settled.trim()) { if (p) { lines.delete(k); return [{ op: "remove", key: k }]; } return []; }
          return [put(line("assistant", d.response_id, settled, false))];
        }
        case "assistant.interrupted": {
          var l = d.response_id ? lines.get(key("assistant", d.response_id)) : lastLiveAssistant();
          if (d.response_id) closed.add(d.response_id);
          if (!l || !l.live) return []; // nothing streaming, or already settled
          closed.add(l.id);
          var spoken = typeof d.spoken_text === "string" && d.spoken_text.trim() ? d.spoken_text.trim() : l.text;
          if (!spoken.trim()) { lines.delete(l.key); return [{ op: "remove", key: l.key }]; }
          return [put(line("assistant", l.id, spoken, false, true))];
        }
        default:
          return [];
      }
    }

    /** A message typed inside the call. */
    function typed(text, id) { return [put(line("user", id || "typed-" + lines.size, String(text).trim(), false))]; }

    return { apply: apply, typed: typed, get state() { return state; } };
  }

  var api = { create: create };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.PAIVoiceCaptions = api;
})(typeof window !== "undefined" ? window : globalThis);
