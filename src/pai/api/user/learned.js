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

  /** Draws the names PAI asks about into `box`, above the chat box; hidden when there are none. `ui` is {h, api, fail}. */
  async function offers(box, ui) {
    const { h, api } = ui;
    let list = [];
    try { list = (await api("/account/learned/proposals")).proposals; } catch { list = []; }
    box.replaceChildren(...list.map(card));
    box.hidden = !list.length;

    function card(item) {
      const node = h("div", { class: "offer", role: "group", "aria-label": item.text });
      async function answer(method, path) {
        try { await api(path + encodeURIComponent(item.id), { method }); }
        catch (e) { if (e.status !== 404) { ui.fail(e.message); return; } }
        node.remove(); box.hidden = !box.childElementCount;
      }
      node.append(h("div", { class: "offer-text" }, item.text), h("div", { class: "offer-actions" },
        h("button", { class: "btn primary", type: "button", onclick: () => answer("POST", "/account/learned/names/") }, "Remember"),
        h("button", { class: "btn ghost", type: "button", onclick: () => answer("DELETE", "/account/learned/proposals/") }, "No")));
      return node;
    }
  }

  root.PAILearned = { mount, offers };
})(typeof window === "undefined" ? globalThis : window);
