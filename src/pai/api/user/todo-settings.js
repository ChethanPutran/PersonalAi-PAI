/* The "To-do" section of the web Settings page (PAI-BIP-012): the user's own list, the same one the app shows and PAI
   changes from chat. Add with an optional due day, tick off (with an undo), reopen, delete.
   The page hands in its own helpers, so this file has no globals but PAITodo and can be tested without a page. */
"use strict";
(function (root) {
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const two = n => String(n).padStart(2, "0");
  /** The day `offset` days from `now`, as the server writes one. */
  const dayText = (now, offset) => {
    const d = new Date(now.getFullYear(), now.getMonth(), now.getDate() + (offset || 0));
    return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`;
  };

  /** "Today 17:00", "Tomorrow", "24 Dec", "3 Jan 2027". The server sends the user's local time: its digits are shown as they come. */
  function dueText(due, now) {
    const m = /^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}:\d{2}))?/.exec(due || "");
    if (!m) return "";
    const day = m[0].slice(0, 10);
    const near = [["Yesterday", -1], ["Today", 0], ["Tomorrow", 1]].find(([, offset]) => dayText(now, offset) === day);
    const year = Number(m[1]) === now.getFullYear() ? "" : " " + m[1];
    return (near ? near[0] : `${Number(m[3])} ${MONTHS[Number(m[2]) - 1]}${year}`) + (m[4] ? " " + m[4] : "");
  }

  /** The open items under their headings; empty headings are left out. */
  function groupItems(items, now) {
    const today = dayText(now);
    const heading = t => (t.overdue ? "Overdue" : !t.due ? "No date" : t.due.slice(0, 10) === today ? "Today" : "Later");
    return ["Overdue", "Today", "Later", "No date"].map(name => [name, items.filter(t => heading(t) === name)]).filter(([, list]) => list.length);
  }

  /** Draws the section into `box`. `ui` is the page's {h, api, toast, confirmDialog, setBusy, empty}. */
  function mount(box, ui) {
    const { h, api } = ui;
    let done = false;     // the ticked-off ones are shown
    let ticked = null;    // the item ticked off last, for Undo
    const path = id => "/todos/" + encodeURIComponent(id);

    /** Sends a change, then shows the list as the server has it. A refusal is shown and leaves the list alone. */
    async function change(request) {
      try { await request(); } catch (e) { ui.toast(e.message, true); return false; }
      await load();
      return true;
    }

    async function setDone(item, on) {
      const before = ticked;
      ticked = on ? item : null;
      if (!await change(() => api(path(item.id), { method: "PATCH", body: { done: on } }))) { ticked = before; await load(); }
    }

    function row(item) {
      const about = [dueText(item.due, new Date()), item.remind ? "reminder set" : "", item.list, item.note].filter(Boolean).join(" · ");
      const tick = h("input", { type: "checkbox", "aria-label": (item.done ? "Reopen " : "Tick off ") + item.title,
        onchange: () => { tick.disabled = true; return setDone(item, !item.done); } });
      tick.checked = item.done;
      return h("div", { class: "list-item" }, tick,
        h("div", { class: "grow" }, h("div", { style: "font-weight:600" }, item.title),
          about ? h("div", { class: "meta", style: item.overdue ? "color:var(--bad)" : null }, about) : null),
        h("button", { class: "btn ghost danger", type: "button", "aria-label": "Delete " + item.title, onclick: async () => {
          if (await ui.confirmDialog(`Delete “${item.title}”?`, "It is deleted for good, with its reminder.", "Delete")) {
            await change(() => api(path(item.id), { method: "DELETE" }));
          }
        } }, "Delete"));
    }

    function addForm(lists) {
      const title = h("input", { class: "input", maxlength: "200", placeholder: "Add a to-do", "aria-label": "Add a to-do" });
      const due = h("input", { class: "input", type: "date", min: dayText(new Date()), "aria-label": "Due day (optional)" });
      const list = h("input", { class: "input", maxlength: "60", placeholder: "List (optional)", "aria-label": "List (optional)", list: "todo-lists" });
      const button = h("button", { class: "btn primary" }, "Add");
      return h("form", { style: "padding:16px 20px", onsubmit: async e => {
        e.preventDefault();
        const body = { title: title.value.trim() };
        if (!body.title) return;
        if (due.value) body.due = due.value;
        if (list.value.trim()) body.list = list.value.trim();
        ui.setBusy(button, true, "Adding…");
        if (!await change(() => api("/todos", { method: "POST", body }))) ui.setBusy(button, false);
      } },
        title, h("datalist", { id: "todo-lists" }, ...lists.map(name => h("option", { value: name }))),
        h("div", { class: "actions" }, due, list, button));
    }

    function offView() {
      const button = h("button", { class: "btn primary", type: "button", onclick: async () => {
        ui.setBusy(button, true, "Turning on…");
        if (!await change(() => api("/plugins/todo/enable", { method: "POST", body: {} }))) ui.setBusy(button, false);
      } }, "Turn on To-do");
      return [ui.empty("To-do is turned off", "Turn it on to keep your to-dos here, or ask PAI to add, find and tick them off."),
        h("div", { class: "actions", style: "padding:0 20px 16px" }, button)];
    }

    async function load() {
      let page;
      try { page = await api("/todos?done=" + done); }
      catch (e) { box.replaceChildren(...(e.status === 403 ? offView() : [h("div", { class: "banner bad" }, e.message)])); return; }
      const groups = done ? (page.items.length ? [["Done", page.items]] : []) : groupItems(page.items, new Date());
      const shown = ticked, view = (label, on) => h("button", { class: "btn" + (done === on ? " primary" : ""), type: "button",
        "aria-pressed": String(done === on), onclick: () => { done = on; ticked = null; return load(); } }, label);
      box.replaceChildren(addForm(page.lists),
        h("div", { class: "actions", style: "padding:0 20px 12px" }, view("Open", false), view("Done", true)),
        ...(shown ? [h("div", { class: "list-item", role: "status" }, h("div", { class: "grow" }, "Done: " + shown.title),
          h("button", { class: "btn", type: "button", onclick: () => setDone(shown, false) }, "Undo"))] : []),
        ...groups.flatMap(([name, items]) => [h("h4", { style: "margin:12px 20px 0" }, name), ...items.map(row)]),
        ...(groups.length ? [] : [ui.empty(done ? "Nothing ticked off yet" : "Nothing to do", done ? "" : "Add something above, or ask PAI.")]));
    }
    return load();
  }

  const exported = { mount, dueText, groupItems };
  if (typeof module !== "undefined" && module.exports) module.exports = exported; else root.PAITodo = exported;
})(typeof self !== "undefined" ? self : this);
