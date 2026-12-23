/* The "Skills" section of the web Settings page (PAI-ORCH-023): the user's step-by-step processes and guides, what each
   still needs, how it last went, on/off and Run. A run is an ordinary chat message, so its steps, approvals and Stop are
   in the chat: the message is handed to the chat page through this tab's own storage, never through its address (a link
   must not be able to start anything). Writing and editing happen in the app or in chat.
   The page hands in its own helpers, so this file has no globals but PAISkills and can be tested without a page. */
"use strict";
(function (root) {
  const HANDOFF_KEY = "pai.chat.send";    // read and removed by the chat page
  const OUTCOMES = { running: "Running", waiting: "Waiting for you", completed: "Done", failed: "Failed", stopped: "Stopped" };

  /** One word of a command, quoted the way the server splits it. */
  const quote = text => (/^[\w@%+=:,./-]+$/.test(text) ? text : "'" + text.replace(/'/g, "'\"'\"'") + "'");

  /** The chat message that starts a run; a value left empty is left out. */
  function runMessage(skill, values) {
    const given = Object.entries(values || {}).filter(([, v]) => String(v).trim() !== "");
    return ["/run", skill.slug, ...given.map(([k, v]) => quote(k + "=" + String(v).trim()))].join(" ");
  }

  /** The line under a skill's name. */
  function statusLine(skill) {
    if (!skill.enabled) return "Switched off";
    if (skill.needs.length) return "Needs " + skill.needs.join(", ");
    if (skill.kind === "guide") return "Guide: PAI reads it when it fits a request";
    const steps = skill.steps.length + (skill.steps.length === 1 ? " step" : " steps"), last = skill.last_run;
    const how = !last ? "" : last.status === "failed" && last.current_step ? "Failed at step " + last.current_step : OUTCOMES[last.status] || last.status;
    return [steps, how && "last run: " + how.toLowerCase(), skill.mostly_fails && "fails more often than it works"].filter(Boolean).join(" · ");
  }

  /** Draws the section into `box`. `ui` is the page's {h, api, sw, toast, empty} and {store: this tab's storage,
      openChat: () => goes to the chat page}. */
  function mount(box, ui) {
    const { h, api } = ui;
    let asking = null;    // the id of the skill whose values are being filled in

    function start(message) { ui.store.setItem(HANDOFF_KEY, message); ui.openChat(); }

    function valuesForm(skill) {
      const inputs = skill.parameters.map(p => {
        const input = h("input", { class: "input", maxlength: "200", placeholder: p.default == null ? "" : String(p.default), "aria-label": p.description || p.name });
        input.required = p.required && p.default == null;
        return [p, input];
      });
      return h("form", { style: "padding:0 20px 16px", onsubmit: e => {
        e.preventDefault();
        start(runMessage(skill, Object.fromEntries(inputs.map(([p, input]) => [p.name, input.value]))));
      } }, ...inputs.map(([p, input]) => h("label", { class: "field" }, h("span", { class: "meta" }, (p.description || p.name) + (input.required ? "" : " (optional)")), input)),
        h("div", { class: "actions" }, h("button", { class: "btn primary" }, "Run")));
    }

    function runButton(skill) {
      if (skill.kind === "guide" || !skill.enabled || skill.needs.length) return null;
      const waits = skill.last_run && skill.last_run.status === "waiting";
      return h("button", { class: "btn", type: "button", "aria-label": (waits ? "Continue " : "Run ") + skill.name, onclick: () => {
        if (waits) return start("/skill continue " + skill.slug);
        if (!skill.parameters.length) return start(runMessage(skill));
        asking = asking === skill.id ? null : skill.id;
        return load();
      } }, waits ? "Continue" : "Run");
    }

    function row(skill) {
      const toggle = ui.sw(skill.enabled, "Use " + skill.name, async on => {    // the switch goes back by itself on a refusal
        await api("/skills/" + encodeURIComponent(skill.id) + "/enabled", { method: "PUT", body: { enabled: on } });
        await load();
      });
      return [h("div", { class: "list-item" },
        h("div", { class: "grow" }, h("div", { style: "font-weight:600" }, skill.name), skill.description ? h("div", { class: "meta" }, skill.description) : null,
          h("div", { class: "meta", style: skill.mostly_fails || (skill.enabled && skill.needs.length) ? "color:var(--bad)" : null }, statusLine(skill))),
        runButton(skill), toggle), asking === skill.id ? valuesForm(skill) : null];
    }

    async function load() {
      let skills;
      try { ({ skills } = await api("/skills")); }
      catch (e) {
        box.replaceChildren(e.status === 403 ? ui.empty("Skills are switched off", "The administrator of this server can switch them on.") : h("div", { class: "banner bad" }, e.message));
        return;
      }
      const groups = [["Mine", skills.filter(s => s.source === "user")], ["From PAI", skills.filter(s => s.source !== "user")]].filter(([, list]) => list.length);
      box.replaceChildren(...groups.flatMap(([name, list]) => [h("h4", { style: "margin:12px 20px 0" }, name), ...list.flatMap(row).filter(Boolean)]),
        ...(groups.length ? [] : [ui.empty("No skills yet", "Ask PAI in chat: make me a skill that ...")]));
    }
    return load();
  }

  const exported = { mount, runMessage, statusLine, HANDOFF_KEY };
  if (typeof module !== "undefined" && module.exports) module.exports = exported; else root.PAISkills = exported;
})(typeof self !== "undefined" ? self : this);
