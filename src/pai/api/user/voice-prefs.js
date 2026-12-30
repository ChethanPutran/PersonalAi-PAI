/* Voice choices that live in this browser: how sensitive the microphone is, how long a pause ends a sentence and
   whether PAI says its steps aloud (left out until chosen, so the server's default applies).
   The settings page writes them, the chat page sends them in `session.start`. Nothing here is a secret. */
(function (root) {
  "use strict";
  var KEY = "pai.voice.prefs";
  var SENS = ["low", "normal", "high"], PAUSE = ["quick", "normal", "relaxed"];
  var DEFAULTS = { vad_sensitivity: "normal", vad_pause: "normal" };
  function clean(o) {
    o = o && typeof o === "object" ? o : {};
    var c = {
      vad_sensitivity: SENS.indexOf(o.vad_sensitivity) >= 0 ? o.vad_sensitivity : DEFAULTS.vad_sensitivity,
      vad_pause: PAUSE.indexOf(o.vad_pause) >= 0 ? o.vad_pause : DEFAULTS.vad_pause,
    };
    if (typeof o.spoken_status === "boolean") c.spoken_status = o.spoken_status;
    return c;
  }
  function load(storage) {
    try { return clean(JSON.parse((storage || root.localStorage).getItem(KEY))); } catch (e) { return clean(null); }
  }
  function save(prefs, storage) {
    var c = clean(prefs);
    try { (storage || root.localStorage).setItem(KEY, JSON.stringify(c)); } catch (e) {}
    return c;
  }
  var api = { KEY: KEY, SENSITIVITY: SENS, PAUSE: PAUSE, DEFAULTS: DEFAULTS, clean: clean, load: load, save: save };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.PAIVoicePrefs = api;
})(typeof window !== "undefined" ? window : globalThis);
