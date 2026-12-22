/* Starter goals and fill-in blanks for the web chat page. Mirrors the app's frontend/lib/home/starter_goals.dart and
 * prompt_template.dart (a test keeps the goal lists and the rules in step). Pure functions, no DOM, no network. */
(function (root) {
  "use strict";
  var MAX_VALUE = 500;
  // `{{` and `}}` are literal braces; `{name}` is a blank: a letter, then letters, digits, spaces or underscores (30 max).
  var TOKEN = /\{\{|\}\}|\{([A-Za-z][A-Za-z0-9_ ]{0,29})\}/g;

  /** The blank names of `text`, in order of first appearance, each once. */
  function blanks(text) {
    var names = [], m;
    TOKEN.lastIndex = 0;
    while ((m = TOKEN.exec(String(text))) !== null) if (m[1] && names.indexOf(m[1]) < 0) names.push(m[1]);
    return names;
  }
  function validValue(v) { var t = String(v == null ? "" : v).trim(); return t.length > 0 && t.length <= MAX_VALUE; }
  /** `text` with every blank replaced by its trimmed value; null when a blank has no valid value. One pass: a value is never re-expanded. */
  function fill(text, values) {
    var names = blanks(text), i;
    for (i = 0; i < names.length; i++) if (!validValue((values || {})[names[i]])) return null;
    TOKEN.lastIndex = 0;
    return String(text).replace(TOKEN, function (whole, name) {
      if (whole === "{{") return "{";
      if (whole === "}}") return "}";
      return String(values[name]).trim();
    });
  }

  var NAMES = { web_search: "Web search", maps: "Maps", documents: "Documents", notes: "Notes", agent: "Agent",
                camera: "Camera", files: "Files", system_server: "Server system info", git_server: "Git (server)" };
  // The built-in plugins a user switches on (the only ones the web page can tell are on); goals that need a device
  // plugin are left to the app, which knows what each device has.
  var BUILTIN = ["web_search", "maps", "documents", "notes", "agent"];
  var STARTERS = [
    { text: "Remind me to stretch every day at 5 pm.", needs: [] },
    { text: "Search the web for today's top technology news and summarize it.", needs: ["web_search"] },
    { text: "Find a pharmacy near me that is open now.", needs: ["maps"] },
    { text: "Make a note to call the dentist tomorrow morning.", needs: ["notes"] },
    { text: "Summarize the document I uploaded.", needs: ["documents"] },
    { text: "Take a photo with my phone.", needs: ["camera"] },
    { text: "List the files in my Downloads folder, newest first.", needs: ["files"] },
    { text: "How much disk space is left on my server?", needs: ["system_server"] },
    { text: "Show the latest commits in my project repository on the server.", needs: ["git_server"] },
    { text: "Start an agent that keeps an eye on my server and tells me what it finds.", needs: ["agent"] }
  ];

  /** Splits goals into those that can run now and those missing a built-in plugin (with its display names).
   *  A goal that needs a device plugin is kept only when `deviceHas(id)` says an online device has it; without that
   *  callback (the list could not be read) such goals are left out. */
  function split(goals, isOn, deviceHas) {
    var ready = [], locked = [];
    goals.forEach(function (g) {
      var ok = g.needs.every(function (id) {
        return BUILTIN.indexOf(id) >= 0 || (typeof deviceHas === "function" && !!deviceHas(id));
      });
      if (!ok) return;
      var missing = g.needs.filter(function (id) { return BUILTIN.indexOf(id) >= 0 && !isOn(id); }).map(function (id) { return NAMES[id] || id; });
      if (missing.length) locked.push({ goal: g, missing: missing }); else ready.push(g);
    });
    return { ready: ready, locked: locked };
  }

  var api = { MAX_VALUE: MAX_VALUE, blanks: blanks, validValue: validValue, fill: fill, STARTERS: STARTERS, NAMES: NAMES,
              BUILTIN: BUILTIN, split: split };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.PAIPromptTools = api;
})(typeof window !== "undefined" ? window : globalThis);
