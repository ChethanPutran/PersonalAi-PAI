/* The buttons under a message of the web chat (ISS-0499): Copy, and Edit on the user's own messages.

   Edit only puts the text back in the message box: PAI has already acted on the sent message, so the changed text goes
   out as a new request. The buttons hold icons and no text, so "find in chat" never matches them. */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.PAIMessageActions = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  const COPIED_MS = 2000;
  const ICONS = {
    copy: "M10 8h8a2 2 0 0 1 2 2v8a2 2 0 0 1 -2 2h-8a2 2 0 0 1 -2 -2v-8a2 2 0 0 1 2 -2zM16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3",
    check: "m5 12 5 5 9-10",
    edit: "M12 20h8M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z",
  };

  /* A draft in the message box is kept: the message goes under it. */
  function withDraft(draft, text) { const d = String(draft || "").trim(); return d ? d + "\n" + text : text; }

  /* The clipboard API exists only on https and localhost; elsewhere the browser copies a selected text box. */
  async function copyText(text, env) {
    const { navigator, document } = env || globalThis;
    if (navigator && navigator.clipboard) {
      try { await navigator.clipboard.writeText(text); return true; } catch { /* refused: try the other way */ }
    }
    const t = document.createElement("textarea");
    t.value = text; t.setAttribute("readonly", ""); t.style.position = "fixed"; t.style.opacity = "0";
    document.body.append(t); t.select();
    try { return Boolean(document.execCommand("copy")); } catch { return false; } finally { t.remove(); }
  }

  function look(button, icon, label) {
    button.innerHTML = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="' + ICONS[icon] + '"/></svg>';
    button.title = label; button.setAttribute("aria-label", label);
  }

  /* `text()` is read on each click (a reply grows while it arrives); `onEdit(text)` only for the user's messages. */
  function create(el, o) {
    const row = el("div", "msg-acts"), copy = el("button"), doCopy = o.copy || copyText;
    copy.type = "button"; look(copy, "copy", "Copy");
    copy.onclick = async () => {
      const ok = await doCopy(o.text());
      look(copy, ok ? "check" : "copy", ok ? "Copied" : "Couldn't copy");
      setTimeout(() => look(copy, "copy", "Copy"), COPIED_MS);
    };
    row.append(copy);
    if (o.onEdit) {
      const edit = el("button"); edit.type = "button"; look(edit, "edit", "Edit and send again");
      edit.onclick = () => o.onEdit(o.text()); row.append(edit);
    }
    return row;
  }

  return { create, copyText, withDraft };
});
