/* The web chat's own dialogs (no browser confirm()/prompt()): the approval prompt for a risky step, and a plain
   confirm. The approval prompt shows what the server built (`ConfirmationInfo`: capability, risk, masked parameters,
   the scopes the SERVER allows) and sends the user's choice to POST /tasks/{id}/confirm or /deny. It never decides
   anything itself: scopes the server did not offer are not shown, and "any parameters" is hidden when the server
   requires some to be pinned. Styles live in chat.html (.dlg*). */
(function (root) {
  "use strict";
  var SCOPE_TEXT = {
    once: ["Just this once", "Ask me again next time."],
    session: ["For this chat", "Don't ask again for this action until the chat ends."],
    always: ["Always (90 days)", "Remember this approval. You can revoke it in Settings."],
  };
  var RISK = { low: "Low risk", medium: "Medium risk", high: "High risk", critical: "Critical risk" };

  /* The lines of the one question for everything a script reads, by device: [{device, places: [{id, text}]}]. */
  function placeGroups(info) {
    var groups = [], byId = {};
    ((info && info.places) || []).forEach(function (p) {
      if (!byId[p.device_id]) groups.push(byId[p.device_id] = { device: p.device_name || p.device_id, places: [] });
      byId[p.device_id].places.push({ id: p.id, text: p.text });
    });
    return groups;
  }

  /* The /confirm body for those places: every id must be one the server asked about. */
  function placesBody(info, chosen) {
    var asked = ((info && info.places) || []).map(function (p) { return p.id; });
    return { scope: "once", places: asked.filter(function (id) { return chosen.indexOf(id) >= 0; }) };
  }

  /* The /confirm body for the user's choice. `info` is the server's confirmation object. */
  function buildBody(info, scope, anyParams, agentTools) {
    info = info || {};
    var allowed = info.allowed_scopes && info.allowed_scopes.length ? info.allowed_scopes : ["once"];
    if (allowed.indexOf(scope) < 0) scope = "once";
    if (scope === "once") return { scope: "once" };
    var body = { scope: scope };
    var keys = info.required_binding_keys || [];
    if (info.can_bind_params) {
      if (keys.length) body.binding = { mode: "keys", keys: keys.slice() };       // must pin them: never "any"
      else if (anyParams) body.binding = { mode: "any", keys: [] };
      else body.binding = info.default_binding || { mode: "exact", keys: [] };
    }
    if (agentTools && scope === "session") body.agent_tools = true;
    return body;
  }

  function el(tag, cls, text) {
    var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e;
  }

  /* Modal shell: backdrop + card, focus trap, Esc = `onEsc`. Returns {card, close}. */
  function modal(labelId, onEsc) {
    var prev = document.activeElement, back = el("div", "dlg-back"), card = el("div", "dlg");
    card.setAttribute("role", "alertdialog"); card.setAttribute("aria-modal", "true"); card.setAttribute("aria-labelledby", labelId);
    back.append(card); document.body.append(back);
    function keys(e) {
      if (e.key === "Escape") { e.preventDefault(); onEsc(); return; }
      if (e.key !== "Tab") return;
      var f = card.querySelectorAll("button:not([disabled]),input:not([disabled])"); if (!f.length) return;
      var first = f[0], last = f[f.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    }
    document.addEventListener("keydown", keys, true);
    requestAnimationFrame(function () { back.classList.add("on"); });
    return { card: card, close: function () {
      document.removeEventListener("keydown", keys, true); back.remove(); if (prev && prev.focus) prev.focus(); } };
  }

  /* Plain yes/no. Resolves true/false. opts: {title, body, yes, no, danger} */
  function ask(opts) {
    return new Promise(function (resolve) {
      var done = false, m = modal("dlg-t", function () { finish(false); });
      function finish(v) { if (done) return; done = true; m.close(); resolve(v); }
      var t = el("h2", "dlg-title", opts.title || "Are you sure?"); t.id = "dlg-t";
      var no = el("button", "btn", opts.no || "Cancel"), yes = el("button", "btn " + (opts.danger ? "danger" : "primary"), opts.yes || "OK");
      no.type = yes.type = "button"; no.onclick = function () { finish(false); }; yes.onclick = function () { finish(true); };
      m.card.append(t, el("p", "dlg-body", opts.body || ""), (function () { var r = el("div", "dlg-actions"); r.append(no, yes); return r; })());
      (opts.danger ? no : yes).focus();
    });
  }

  /* Text input. Resolves the new text, or null. opts: {title, label, value, ok} */
  function promptText(opts) {
    return new Promise(function (resolve) {
      var done = false, m = modal("dlg-t", function () { finish(null); });
      function finish(v) { if (done) return; done = true; m.close(); resolve(v); }
      var t = el("h2", "dlg-title", opts.title || "Enter a value"); t.id = "dlg-t";
      var input = el("input", "dlg-input"); input.type = "text"; input.value = opts.value || ""; input.maxLength = 256;
      input.setAttribute("aria-label", opts.label || opts.title || "Value");
      var no = el("button", "btn", "Cancel"), ok = el("button", "btn primary", opts.ok || "Save");
      no.type = ok.type = "button"; no.onclick = function () { finish(null); }; ok.onclick = function () { finish(input.value); };
      input.addEventListener("keydown", function (e) { if (e.key === "Enter") { e.preventDefault(); finish(input.value); } });
      var r = el("div", "dlg-actions"); r.append(no, ok);
      m.card.append(t, input, r); input.focus(); input.select();
    });
  }

  /* The approval prompt. `req` = the chat stream's `confirm` event {task_id, capability, reason, confirmation}.
     opts: {api(path, {method, body}) -> Promise (throws Error with a readable message), deviceName(id) -> text|null}.
     Returns {close()} so the page can remove it when the step was answered elsewhere. */
  function approval(req, opts) {
    if (((req.confirmation || {}).places || []).length) return reading(req, opts);
    var info = req.confirmation || {}, cap = info.capability || req.capability || "this action";
    var allowed = info.allowed_scopes && info.allowed_scopes.length ? info.allowed_scopes : ["once"];
    var closed = false, scope = "once", anyParams = false, agentTools = false, busy = false;
    var m = modal("dlg-t", function () { answer(false); });
    var risk = String(info.risk || "medium").toLowerCase();

    var head = el("div", "dlg-head"), badge = el("span", "dlg-risk r-" + risk, RISK[risk] || risk);
    var t = el("h2", "dlg-title", "Approve this action?"); t.id = "dlg-t"; head.append(t, badge);
    m.card.append(head);
    m.card.append(el("p", "dlg-body", req.reason || info.reason || "PAI wants to run an action and needs your permission first."));

    var what = el("div", "dlg-what"); what.append(el("span", "dlg-k", "Action"), el("code", "dlg-cap", cap));
    var dev = opts.deviceName && info.device_id ? opts.deviceName(info.device_id) : null; if (dev) { what.append(el("span", "dlg-k", "On"), el("span", "", dev)); }
    m.card.append(what);

    var rows = (info.facts || []).concat(info.parameters_summary || []);
    if (rows.length) {
      var dl = el("dl", "dlg-params");
      rows.forEach(function (p) { dl.append(el("dt", "", p.name), el("dd", "", p.value_preview)); });
      m.card.append(dl);
    }
    if ((info.untrusted_inputs || []).length)
      m.card.append(el("p", "dlg-warn", "Part of this request came from content PAI read (a web page, file or message), so it can only be approved once."));

    var err = el("p", "dlg-err"); err.setAttribute("role", "alert"); err.hidden = true;
    var extra = el("div", "dlg-extra");
    function drawExtra() {
      extra.replaceChildren();
      if (scope !== "once" && info.can_bind_params && !(info.required_binding_keys || []).length) {
        var lab = el("label", "dlg-check"), cb = el("input"); cb.type = "checkbox"; cb.checked = anyParams;
        cb.onchange = function () { anyParams = cb.checked; };
        lab.append(cb, el("span", "", "Any parameters (not only these exact ones)")); extra.append(lab);
      }
      if (scope === "session" && (info.agent_tools || []).length) {
        var l2 = el("label", "dlg-check"), c2 = el("input"); c2.type = "checkbox"; c2.checked = agentTools;
        c2.onchange = function () { agentTools = c2.checked; };
        l2.append(c2, el("span", "", "Also approve the agent's other tools for this chat: " + info.agent_tools.join(", "))); extra.append(l2);
      }
    }
    if (allowed.length > 1) {
      var fs = el("div", "dlg-scopes"); fs.setAttribute("role", "radiogroup"); fs.setAttribute("aria-label", "How long to allow it");
      allowed.forEach(function (s) {
        var tx = SCOPE_TEXT[s] || [s, ""], lab = el("label", "dlg-scope"), r = el("input");
        r.type = "radio"; r.name = "dlg-scope"; r.value = s; r.checked = s === scope;
        r.onchange = function () { scope = s; drawExtra(); };
        var b = el("span", "dlg-scope-t"); b.append(el("b", "", tx[0]), el("small", "", tx[1]));
        lab.append(r, b); fs.append(lab);
      });
      m.card.append(fs);
    }
    m.card.append(extra, err);

    var deny = el("button", "btn", "Deny"), ok = el("button", "btn primary", "Approve");
    deny.type = ok.type = "button";
    var bar = el("div", "dlg-actions"); bar.append(deny, ok); m.card.append(bar);
    deny.onclick = function () { answer(false); }; ok.onclick = function () { answer(true); };
    deny.focus();                                  // the safe choice has focus: Enter never approves by accident

    function close() { if (closed) return; closed = true; m.close(); }
    async function answer(yes) {
      if (busy || closed) return; busy = true; deny.disabled = ok.disabled = true; err.hidden = true;
      var id = encodeURIComponent(req.task_id);
      try {
        if (yes) await opts.api("/tasks/" + id + "/confirm", { method: "POST", body: buildBody(info, scope, anyParams, agentTools) });
        else await opts.api("/tasks/" + id + "/deny", { method: "POST", body: {} });
        close();
      } catch (e) {
        busy = false; deny.disabled = ok.disabled = false;            // the task stays pending: show why, let them retry
        err.textContent = (e && e.message) || "That did not work. Try again."; err.hidden = false;
      }
    }
    return { close: close };
  }

  /* Everything a script wants to read, in one question: Allow all, choose some, or No. Same `req` and `opts` as above. */
  function reading(req, opts) {
    var info = req.confirmation, closed = false, busy = false, choosing = false;
    var chosen = info.places.map(function (p) { return p.id; });
    var m = modal("dlg-t", function () { answer(false); });
    var t = el("h2", "dlg-title", "PAI wants to read"); t.id = "dlg-t";
    var list = el("div", "dlg-places"), err = el("p", "dlg-err"); err.setAttribute("role", "alert"); err.hidden = true;
    var no = el("button", "btn", "No"), pick = el("button", "btn", "Choose…"), ok = el("button", "btn primary", "Allow");
    function draw() {
      list.replaceChildren();
      placeGroups(info).forEach(function (g) {
        list.append(el("span", "dlg-k", g.device));
        g.places.forEach(function (p) {
          if (!choosing) { list.append(el("code", "dlg-cap", p.text)); return; }
          var lab = el("label", "dlg-check"), cb = el("input"); cb.type = "checkbox"; cb.checked = chosen.indexOf(p.id) >= 0;
          cb.onchange = function () {
            chosen = cb.checked ? chosen.concat(p.id) : chosen.filter(function (id) { return id !== p.id; });
            ok.disabled = !chosen.length;
          };
          lab.append(cb, el("code", "dlg-cap", p.text)); list.append(lab);
        });
      });
      ok.textContent = choosing ? "Allow selected" : "Allow"; pick.hidden = choosing || info.places.length < 2;
    }
    draw();
    m.card.append(t, list, el("p", "dlg-body", "Only to read, and only for this request. PAI cannot change anything there."), err);
    var bar = el("div", "dlg-actions"); bar.append(no, pick, ok); m.card.append(bar);
    no.type = pick.type = ok.type = "button";
    no.onclick = function () { answer(false); }; ok.onclick = function () { answer(true); };
    pick.onclick = function () { choosing = true; draw(); var first = list.querySelector("input"); if (first) first.focus(); };
    no.focus();                                    // the safe choice has focus

    function close() { if (closed) return; closed = true; m.close(); }
    async function answer(yes) {
      if (busy || closed) return; busy = true; no.disabled = pick.disabled = ok.disabled = true; err.hidden = true;
      var id = encodeURIComponent(req.task_id);
      try {
        if (yes) await opts.api("/tasks/" + id + "/confirm", { method: "POST", body: placesBody(info, chosen) });
        else await opts.api("/tasks/" + id + "/deny", { method: "POST", body: {} });
        close();
      } catch (e) {
        busy = false; no.disabled = pick.disabled = false; ok.disabled = !chosen.length;
        err.textContent = (e && e.message) || "That did not work. Try again."; err.hidden = false;
      }
    }
    return { close: close };
  }

  var api = { buildBody: buildBody, placeGroups: placeGroups, placesBody: placesBody, ask: ask, promptText: promptText, approval: approval, SCOPE_TEXT: SCOPE_TEXT };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.PAIDialogs = api;
})(typeof window !== "undefined" ? window : globalThis);
