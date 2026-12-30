/* The buttons under a message of the web chat (ISS-0499): Copy, and Edit on the user's own messages.

   Sending an edited message deletes the old one and everything after it, and the chat goes on from the new text
   (ISS-0507). What PAI already did for the removed messages is not undone. The buttons hold icons and no text, so "find in chat" never matches them. */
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

  /* The id the page gives a message it sends: known before the server answers, so a stopped message can be edited too.
     (`crypto.randomUUID` exists only on https and localhost.) */
  function newId(random) {
    const bytes = random ? random(16) : crypto.getRandomValues(new Uint8Array(16));
    return Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("");
  }

  /* Which saved message to replace: the first of `later` ({id, text}: the edited message and the user's messages after
     it) that the server has. A message that never reached the server has nothing to remove: null. */
  function editTarget(saved, later) {
    const mine = (saved || []).filter(m => m.role === "user");
    for (const l of later) {
      const same = l.id ? mine.filter(m => m.id === l.id) : mine.filter(m => String(m.content).trim() === String(l.text).trim());
      if (same.length) return same[same.length - 1].id;
    }
    return null;
  }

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
      const edit = el("button"); edit.type = "button"; look(edit, "edit", "Edit");
      edit.onclick = () => o.onEdit(o.text()); row.append(edit);
    }
    return row;
  }

  return { create, copyText, editTarget, newId };
});
