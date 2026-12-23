/* The "Integrations" section of the web Settings page (PAI-PLG-019): the outside services PAI can use, connecting one
   (with a token when it needs one), a switch for each action, a new token, and Disconnect.
   The page hands in its own helpers, so this file has no globals but PAIIntegrations and can be tested without a page. */
"use strict";
(function (root) {
  const EFFECTS = [["read", "Looks at"], ["write", "Changes, after asking you"], ["outward", "Sends or shares, asks every time"],
    ["destructive", "Deletes, asks every time"]];

  /** "list_issues" or "list-issues" as people read it: "List issues". */
  function toolLabel(name) {
    const words = String(name).replace(/[_-]/g, " ").trim();
    return words ? words[0].toUpperCase() + words.slice(1) : name;
  }

  /** The line under a service's name. */
  function statusLine(service) {
    const c = service.connection;
    if (!c) return service.description;
    if (c.status === "needs_reconnect" && service.auth === "oauth") return "Your sign-in there has ended. Sign in again to keep using it.";
    if (c.status === "needs_reconnect") return "Needs a new token: the service no longer accepts the one PAI has.";
    return `${c.account ? "Connected as " + c.account : "Connected"} · ${c.tools_on} of ${c.tools_total} actions on`;
  }

  /** The actions under their headings, looking first; an effect this page does not know goes last. */
  function groupTools(tools) {
    const known = new Set(EFFECTS.map(e => e[0]));
    const groups = EFFECTS.map(([effect, heading]) => [heading, tools.filter(t => t.effect === effect)]);
    groups.push(["Not checked by PAI, always asks", tools.filter(t => !known.has(t.effect))]);
    return groups.filter(([, list]) => list.length);
  }

  /** Draws the section into `box`. `ui` is the page's {h, api, sw, toast, confirmDialog, setBusy, empty} and
      {openTab: () => a new empty tab or null, onReturn: (run) => runs it whenever the user comes back to this page}. */
  function mount(box, ui) {
    const { h, api } = ui;
    const path = (id, rest) => "/integrations/" + encodeURIComponent(id) + (rest || "");
    let open = null;    // the connection whose actions are shown
    let signingIn = false;    // the user went to another tab to sign in: look again when they return

    /** Runs a button's request; a refusal is shown in `errors` (or a toast) and the button works again. */
    async function act(button, label, errors, request) {
      ui.setBusy(button, true, label);
      try { await request(); }
      catch (e) {
        ui.setBusy(button, false);
        if (errors) { errors.textContent = e.message; errors.hidden = false; } else ui.toast(e.message, true);
        return;
      }
      await load();
    }

    /** The field a token is pasted into. The token is sent once and never kept by the page. */
    function tokenForm(service, send) {
      const input = h("input", { class: "input", type: "password", autocomplete: "off", required: true, "aria-label": service.name + " token" });
      const errors = h("div", { class: "op-err", role: "alert", hidden: true });
      const button = h("button", { class: "btn primary" }, "Connect");
      return h("form", { style: "padding:0 20px 16px", onsubmit: e => {
        e.preventDefault(); errors.hidden = true;
        const token = input.value.trim();
        if (token) return act(button, "Trying it…", errors, () => send(token));
      } },
        h("p", { class: "meta" }, service.token_help),
        h("div", { class: "actions" }, input, button), errors,
        h("p", { class: "meta" }, "PAI tries it now, keeps it encrypted on your server and never shows it again."));
    }

    /** The form under a row, opened and closed by its button. */
    function tokenPanel(service, label, send, primary) {
      const panel = h("div", { hidden: true }, tokenForm(service, send));
      const button = h("button", { class: "btn" + (primary ? " primary" : ""), type: "button", onclick: () => { panel.hidden = !panel.hidden; } }, label);
      return { panel, button };
    }

    /** Sends the user to the service's sign-in in a new tab. The tab is opened at once: browsers block one opened later. */
    function signInButton(service, label, primary) {
      const button = h("button", { class: "btn" + (primary ? " primary" : ""), type: "button", onclick: async () => {
        const tab = ui.openTab();
        if (!tab) { ui.toast("Your browser blocked the new tab. Allow pop-ups for this page and try again.", true); return; }
        ui.setBusy(button, true, "Opening…");
        try {
          const { url } = await api(path(service.id, "/sign-in"), { method: "POST" });
          signingIn = true;
          tab.location.replace(url);
        } catch (e) { tab.close(); ui.toast(e.message, true); }
        ui.setBusy(button, false);
      } }, label);
      return button;
    }

    function disconnectButton(service) {
      const button = h("button", { class: "btn ghost danger", type: "button", onclick: async () => {
        const sure = await ui.confirmDialog(`Disconnect ${service.name}?`,
          `PAI forgets the ${service.auth === "oauth" ? "sign-in" : "token"} and can no longer use ${service.name}. Skills and schedules that use it will stop working.`, "Disconnect");
        if (sure) await act(button, "Disconnecting…", null, () => api(path(service.connection.id), { method: "DELETE" }));
      } }, "Disconnect");
      return button;
    }

    /** What PAI can do at the service, with a switch for each action. */
    async function showTools(service, into) {
      const id = service.connection.id;
      let tools;
      try { ({ tools } = await api(path(id, "/tools"))); }
      catch (e) { into.replaceChildren(h("div", { class: "banner bad" }, e.message)); return; }
      const note = service.custom && h("p", { class: "meta", style: "padding:0 20px" },
        "PAI did not check this server. The texts below are its own. Read them, then switch on only what you need.");
      into.replaceChildren(...(note ? [note] : []), ...groupTools(tools).flatMap(([heading, list]) => [
        h("h4", { style: "margin:12px 20px 0" }, heading),
        ...list.map(t => h("div", { class: "list-item" },
          h("div", { class: "grow" }, h("div", { style: "font-weight:600" }, toolLabel(t.name)), h("div", { class: "meta" }, t.description)),
          ui.sw(t.enabled, toolLabel(t.name), on => api(path(id, "/tools/" + encodeURIComponent(t.name)), { method: "PUT", body: { enabled: on } })))),
      ]));
    }

    function row(service) {
      const head = (...buttons) => h("div", { class: "list-item" },
        h("div", { class: "grow" }, h("div", { style: "font-weight:650" }, service.name), h("div", { class: "meta" }, statusLine(service))), ...buttons);
      const link = service.connection;
      if (!link && service.auth === "token") {
        const { panel, button } = tokenPanel(service, "Connect", token => api(path(service.id, "/connect"), { method: "POST", body: { token } }), true);
        return h("div", {}, head(button), panel);
      }
      if (!link && service.auth === "oauth") return h("div", {}, head(signInButton(service, "Connect", true)));
      if (!link) {
        const button = h("button", { class: "btn primary", type: "button",
          onclick: () => act(button, "Connecting…", null, () => api(path(service.id, "/connect"), { method: "POST", body: {} })) }, "Connect");
        return h("div", {}, head(button));
      }
      const tools = h("div", { hidden: open !== link.id });
      const manage = h("button", { class: "btn", type: "button", "aria-expanded": String(open === link.id), onclick: () => {
        open = open === link.id ? null : link.id;
        tools.hidden = open !== link.id; manage.setAttribute("aria-expanded", String(!tools.hidden));
        if (!tools.hidden) return showTools(service, tools);
      } }, "Actions");
      if (open === link.id) showTools(service, tools);
      const buttons = [manage];
      let panel = null;
      if (service.auth === "token") {
        const renew = tokenPanel(service, "New token", token => api(path(link.id, "/token"), { method: "PUT", body: { token } }), link.status === "needs_reconnect");
        buttons.push(renew.button); panel = renew.panel;
      }
      if (service.custom) {
        const look = h("button", { class: "btn", type: "button", title: "New and changed actions are switched off until you switch them on",
          onclick: () => act(look, "Asking…", null, () => api(path(link.id, "/look-again"), { method: "POST", body: {} })) }, "Look for new actions");
        buttons.push(look);
      }
      if (service.auth === "oauth") buttons.push(signInButton(service, "Sign in again", link.status === "needs_reconnect"));
      buttons.push(disconnectButton(service));
      return h("div", {}, head(...buttons), panel, tools);
    }

    /** Adding an MCP server by its address, for those the server lets do so. */
    function addForm() {
      const field = (label, more) => h("input", { class: "input", "aria-label": label, placeholder: label, autocomplete: "off", ...more });
      const name = field("Name", { required: true, maxlength: "60" }), url = field("https://example.com/mcp", { type: "url", required: true, "aria-label": "Address" });
      const token = field("Token, if it needs one", { type: "password" });
      const errors = h("div", { class: "op-err", role: "alert", hidden: true });
      const button = h("button", { class: "btn primary" }, "Add");
      const form = h("form", { hidden: true, style: "padding:0 20px 16px", onsubmit: e => {
        e.preventDefault(); errors.hidden = true;
        const body = { name: name.value.trim(), url: url.value.trim() };
        if (token.value.trim()) body.token = token.value.trim();
        if (body.name && body.url) return act(button, "Trying it…", errors, () => api("/integrations/custom", { method: "POST", body }));
      } }, h("div", { class: "actions" }, name, url, token, button), errors,
        h("p", { class: "meta" }, "PAI tries it now. Only you can use it, its actions start switched off, and PAI asks before each one. What you ask it to do there is sent to that server."));
      const open = h("button", { class: "btn", type: "button", onclick: () => { form.hidden = !form.hidden; } }, "Add a server");
      return h("div", { style: "border-top:1px solid var(--line)" }, h("div", { class: "list-item" },
        h("div", { class: "grow" }, h("div", { class: "meta" }, "Do you have the address of another MCP server? PAI can use that too.")), open), form);
    }

    async function load() {
      let services, can_add;
      try { ({ services, can_add } = await api("/integrations")); }
      catch (e) {
        box.replaceChildren(e.status === 403 ? ui.empty("Switched off", "Integrations are switched off on this server.") : h("div", { class: "banner bad" }, e.message));
        return;
      }
      box.replaceChildren(...(services.length ? services.map((s, i) => h("div", { style: i ? "border-top:1px solid var(--line)" : null }, row(s))) : [ui.empty("No services yet", "This server offers none.")]), ...(can_add ? [addForm()] : []));
    }
    // Only after a sign-in was started: drawing the section again would clear a token being pasted.
    ui.onReturn(() => { if (signingIn) { signingIn = false; return load(); } });
    return load();
  }

  const exported = { mount, toolLabel, statusLine, groupTools };
  if (typeof module !== "undefined" && module.exports) module.exports = exported; else root.PAIIntegrations = exported;
})(typeof self !== "undefined" ? self : this);
