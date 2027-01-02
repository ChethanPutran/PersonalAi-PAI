// What PAI noticed, on the web pages (src/pai/api/user/suggestions.js), drawn into a tiny stand-in for the page:
// what "Do it" and "Not now" send, and what the Settings pickers save.
import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

createRequire(import.meta.url)("../../../src/pai/api/user/suggestions.js");
const { offers, settings } = globalThis.PAISuggestions;

function h(tag, a, ...kids) {
  const el = { tag, a: a || {}, value: "", kids: kids.flat().filter(k => k != null && k !== false),
    replaceChildren(...next) { el.kids = next; }, append(...next) { el.kids.push(...next); },
    remove() { el.removed = true; }, get childElementCount() { return el.kids.filter(k => !k.removed).length; } };
  return el;
}
const all = el => (typeof el === "string" ? [] : [el, ...el.kids.flatMap(all)]);
const text = el => (typeof el === "string" ? el : el.removed ? "" : el.kids.map(text).join(" "));
const button = (box, label) => all(box).find(e => e.tag === "button" && text(e) === label);
const labelled = (box, label) => all(box).find(e => e.a["aria-label"] === label);

const offer = { id: "s/1", title: "nas: disk nearly full", request_text: "Show what is using the space on nas." };

test("an offer shows what it will ask, and Do it sends exactly that", async () => {
  const box = h("div"), taken = [];
  await offers(box, { h, api: async () => ({ suggestions: [offer, { id: "2", title: "only told", request_text: "" }] }),
    accept: (t, id) => { taken.push([t, id]); return true; }, fail: () => {} });
  assert.match(text(box), /disk nearly full.*Show what is using/);
  assert.doesNotMatch(text(box), /only told/);
  button(box, "Do it").a.onclick();
  assert.deepEqual(taken, [[offer.request_text, offer.id]]);
  assert.equal(box.hidden, true);
});

test("an offer stays when the chat is busy, and Not now dismisses it", async () => {
  const box = h("div"), sent = [];
  await offers(box, { h, fail: () => {}, accept: () => false,
    api: async (path, opts = {}) => { if (opts.method) sent.push([opts.method, path]); return { suggestions: [offer] }; } });
  button(box, "Do it").a.onclick();
  assert.equal(box.hidden, false);
  await button(box, "Not now").a.onclick();
  assert.deepEqual(sent, [["POST", "/suggestions/s%2F1/dismiss"]]);
  assert.equal(box.hidden, true);
});

test("nothing is shown when suggestions are off", async () => {
  const box = h("div");
  await offers(box, { h, api: async () => { throw Object.assign(new Error("off"), { status: 404 }); }, accept: () => true, fail: () => {} });
  assert.equal(box.hidden, true);
});

test("the settings save one kind, and quiet hours can be set and cleared", async () => {
  const box = h("div"), sent = [];
  let state = { levels: { job_failed: "suggest", job_stuck: "suggest", disk_full: "tell", work_waiting: "off" }, quiet_hours: null };
  await settings(box, { h, toast: () => {}, empty: t => h("div", {}, t), api: async (path, opts = {}) => {
    if (opts.method) { sent.push(opts.body); if (opts.body.quiet_hours) state = { ...state, quiet_hours: opts.body.quiet_hours }; }
    return state;
  } });
  const disk = labelled(box, "A device's disk is nearly full");
  assert.equal(disk.value, "tell");
  disk.value = "off"; await disk.a.onchange();
  const from = labelled(box, "Quiet from"); from.value = "22"; await from.a.onchange();
  const again = labelled(box, "Quiet from"); again.value = ""; await again.a.onchange();
  assert.deepEqual(sent, [{ levels: { disk_full: "off" } }, { quiet_hours: { start: 22, end: 7 } }, { clear_quiet_hours: true }]);
});
