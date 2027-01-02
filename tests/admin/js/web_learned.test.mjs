// "What PAI has learned" on the web Settings page (src/pai/api/user/learned.js): what Forget and Forget all send.
import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

createRequire(import.meta.url)("../../../src/pai/api/user/learned.js");

function h(tag, a, ...kids) {
  const el = { tag, a: a || {}, kids: kids.flat().filter(k => k != null), replaceChildren(...next) { el.kids = next; } };
  return el;
}
const all = el => (typeof el === "string" ? [] : [el, ...el.kids.flatMap(all)]);
const text = el => (typeof el === "string" ? el : el.kids.map(text).join(" "));
const button = (box, label) => all(box).find(e => e.tag === "button" && text(e) === label);

test("each entry can be forgotten, and everything only after a second question", async () => {
  let items = [{ kind: "lesson", id: "a/1", text: "docker.logs looks first" }], sure = false;
  const sent = [], box = h("div");
  await globalThis.PAILearned.mount(box, { h, toast: () => {}, empty: t => h("div", {}, t), confirmDialog: async () => sure,
    api: async (path, opts = {}) => { if (opts.method) sent.push([opts.method, path]); return { items }; } });
  assert.match(text(box), /docker.logs looks first/);
  await button(box, "Forget all").a.onclick();
  assert.deepEqual(sent, []);
  sure = true;
  await button(box, "Forget all").a.onclick();
  items = [];
  await button(box, "Forget").a.onclick();
  assert.deepEqual(sent, [["DELETE", "/account/learned"], ["DELETE", "/account/learned/lesson/a%2F1"]]);
  assert.match(text(box), /Nothing learned yet/);
});
