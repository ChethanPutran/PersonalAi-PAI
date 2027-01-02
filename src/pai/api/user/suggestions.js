/* What PAI noticed and offers to do (PAI-AGT-008): the cards above the chat box and the section of the web Settings
   page. The page hands in its own helpers, so this file has no globals but PAISuggestions and can be tested without a
   page. "Do it" is an ordinary message the user sends; nothing here runs anything. */
"use strict";
(function (root) {
  const KINDS = [
    ["job_failed", "A watched job fails"],
    ["job_stuck", "A watched job is stuck"],
    ["disk_full", "A device's disk is nearly full"],
    ["work_waiting", "A device is back and work is waiting for it"],
  ];
  const LEVELS = [["off", "Nothing"], ["tell", "Tell me"], ["suggest", "Offer to act"]];

  /** Draws the open offers into `box`; hidden when there are none or suggestions are off. `ui` is {h, api, accept, fail}. */
  async function offers(box, ui) {
    const { h, api } = ui;
    let list = [];
    try { list = (await api("/suggestions")).suggestions.filter(s => s.request_text); } catch { list = []; }
    box.replaceChildren(...list.map(card));
    box.hidden = !list.length;

    function card(item) {
      const node = h("div", { class: "offer", role: "group", "aria-label": item.title });
      const gone = () => { node.remove(); box.hidden = !box.childElementCount; };
      const now = h("button", { class: "btn primary", type: "button", onclick: () => {
        if (ui.accept(item.request_text, item.id)) gone();
      } }, "Do it");
      const no = h("button", { class: "btn ghost", type: "button", onclick: async () => {
        no.disabled = true;
        try { await api("/suggestions/" + encodeURIComponent(item.id) + "/dismiss", { method: "POST" }); }
        catch (e) { if (e.status !== 404) { no.disabled = false; ui.fail(e.message); return; } }
        gone();
      } }, "Not now");
      node.append(h("strong", {}, item.title), h("div", { class: "offer-text" }, item.request_text), h("div", { class: "offer-actions" }, now, no));
      return node;
    }
  }

  /** The Settings section: one row per kind, and quiet hours. `ui` is {h, api, toast, empty}. */
  async function settings(box, ui) {
    const { h, api } = ui;
    let current;
    try { current = await api("/suggestions/levels"); }
    catch (e) { box.replaceChildren(ui.empty(e.status === 404 ? "Suggestions are turned off on this server." : e.message)); return; }

    async function save(body) {
      try { current = await api("/suggestions/levels", { method: "PUT", body }); ui.toast("Saved"); }
      catch (e) { ui.toast(e.message, true); }
      draw();
    }

    function picker(label, options, value, onchange) {
      const select = h("select", { "aria-label": label, onchange: () => onchange(select.value) },
        ...options.map(([v, text]) => h("option", { value: v }, text)));
      select.value = value;
      return select;
    }

    function draw() {
      const rows = KINDS.map(([kind, label]) => h("div", { class: "list-item" }, h("div", { class: "grow" }, label),
        picker(label, LEVELS, current.levels[kind], level => save({ levels: { [kind]: level } }))));
      const quiet = current.quiet_hours;
      const hours = Array.from({ length: 24 }, (_, n) => [String(n), String(n).padStart(2, "0") + ":00"]);
      const from = picker("Quiet from", [["", "Never"], ...hours], quiet ? String(quiet.start) : "", v =>
        save(v === "" ? { clear_quiet_hours: true } : { quiet_hours: { start: Number(v), end: quiet ? quiet.end : 7 } }));
      const until = quiet ? picker("Quiet until", hours, String(quiet.end), v => save({ quiet_hours: { start: quiet.start, end: Number(v) } })) : null;
      box.replaceChildren(...rows, h("div", { class: "list-item" },
        h("div", { class: "grow" }, h("div", {}, "Quiet hours"), h("div", { class: "meta" }, "No push in these hours; you still see it in PAI.")),
        from, until));
    }
    draw();
  }

  root.PAISuggestions = { offers, settings };
})(typeof window === "undefined" ? globalThis : window);
