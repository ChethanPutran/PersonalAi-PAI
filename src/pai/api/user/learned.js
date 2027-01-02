/* "What PAI has learned" in the web Settings page (PAI-MEM-014): the caller's own entries, each of which can be
   forgotten. The page hands in its own helpers, so this file has no globals but PAILearned and can be tested without
   a page. */
"use strict";
(function (root) {
  /** Draws the section into `box`. `ui` is the page's {h, api, toast, confirmDialog, empty}. */
  async function mount(box, ui) {
    const { h, api } = ui;
    let items;
    try { items = (await api("/account/learned")).items; }
    catch (e) { box.replaceChildren(ui.empty(e.message)); return; }

    async function forget(path) {
      try { await api(path, { method: "DELETE" }); } catch (e) { if (e.status !== 404) { ui.toast(e.message, true); return; } }
      await mount(box, ui);
    }

    if (!items.length) { box.replaceChildren(ui.empty("Nothing learned yet.")); return; }
    const rows = items.map(item => h("div", { class: "list-item" }, h("div", { class: "grow" }, item.text),
      h("button", { class: "btn ghost danger", type: "button", "aria-label": "Forget: " + item.text,
        onclick: () => forget(`/account/learned/${item.kind}/${encodeURIComponent(item.id)}`) }, "Forget")));
    box.replaceChildren(...rows, h("div", { class: "list-item" }, h("div", { class: "grow" }),
      h("button", { class: "btn ghost danger", type: "button", onclick: async () => {
        if (await ui.confirmDialog("Forget everything PAI has learned?", "It cannot be brought back.", "Forget all")) await forget("/account/learned");
      } }, "Forget all")));
  }

  root.PAILearned = { mount };
})(typeof window === "undefined" ? globalThis : window);
