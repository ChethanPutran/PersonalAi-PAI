/* The steps of a running skill in the web chat (PAI-ORCH-023): a live checklist from the stream's `skill.run` and
   `skill.step` frames, and the buttons to answer a checkpoint (`skill.waiting`). The tool calls inside a step stay in the
   activity feed. `el(tag, class, text)` is the page's own helper; every text is set as text, never as HTML. */
"use strict";
(function (root) {
  const MARK = { pending: "\u25e6", planning: "\u2022", running: "\u2022", done: "\u2713", failed: "\u2717", skipped: "\u2013" };
  const LOOK = { pending: "wait", planning: "run", running: "run", done: "ok", failed: "bad", skipped: "wait" };    // the feed's row styles

  /** The checklist of one request: hidden until a skill starts. */
  function create(el) {
    const box = el("div", "steps skill"), head = el("div", "skill-name"), rows = {};
    box.hidden = true; box.append(head);
    let name = "";
    const title = () => {
      const all = Object.values(rows), over = all.filter(r => ["done", "failed", "skipped"].includes(r.status)).length;
      head.textContent = name + " \u00b7 " + over + " of " + all.length + " done";
    };
    function set(d) {
      let r = rows[d.step];
      if (!r) {
        const row = el("div", "st"), mark = el("span", "ic"), text = el("span");
        row.append(mark, text); box.append(row); r = rows[d.step] = { row, mark, text };
      }
      r.status = d.status; r.row.dataset.s = LOOK[d.status] || "wait"; r.mark.textContent = MARK[d.status] || MARK.pending;
      r.text.textContent = d.step + ". " + d.title + (d.note ? " \u2014 " + d.note : "");
    }
    return { box,
      run(d) { name = d.name || "Skill"; for (const s of d.steps || []) set(s); box.hidden = false; title(); },
      step(d) { if (box.hidden) return; set(d); title(); } };
  }

  /** The answers to a checkpoint. `send(message)` sends a chat message, `write(text)` puts one in the composer. */
  function answers(el, waiting, { send, write }) {
    const row = el("div", "skill-answers");
    const add = (label, act) => { const b = el("button", "btn", label); b.type = "button"; b.onclick = () => { if (act() !== false) row.remove(); }; row.append(b); };
    add("Continue", () => send("/skill continue"));
    if (waiting.can_change) add("Change it", () => { write("change it: "); return false; });
    add("Stop here", () => send("/skill stop"));
    return row;
  }

  const exported = { create, answers };
  if (typeof module !== "undefined" && module.exports) module.exports = exported; else root.PAISkillRun = exported;
})(typeof self !== "undefined" ? self : this);
