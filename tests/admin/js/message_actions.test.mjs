// The Copy and Edit buttons under a web chat message (ISS-0499).
import { createRequire } from "node:module";
import assert from "node:assert/strict";
import test from "node:test";

const A = createRequire(import.meta.url)("../../../src/pai/api/user/message-actions.js");

function el() {
  return { attrs: {}, kids: [], style: {}, append(...k) { this.kids.push(...k); }, setAttribute(k, v) { this.attrs[k] = v; }, select() {}, remove() { this.gone = true; } };
}

test("copy takes the text as it is when clicked, and says so", async t => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let text = "half", got = null;
  const [copy, ...rest] = A.create(el, { text: () => text, copy: async s => { got = s; return true; } }).kids;
  assert.equal(rest.length, 0);   // PAI's messages have no Edit
  text = "**whole** reply"; await copy.onclick();
  assert.equal(got, "**whole** reply");
  assert.equal(copy.attrs["aria-label"], "Copied");
  t.mock.timers.tick(2000);
  assert.equal(copy.attrs["aria-label"], "Copy");
});

test("a copy that failed never says Copied", async t => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const [copy] = A.create(el, { text: () => "x", copy: async () => false }).kids;
  await copy.onclick();
  assert.equal(copy.attrs["aria-label"], "Couldn't copy");
});

test("edit hands over the text and keeps a draft", () => {
  let got = null;
  const kids = A.create(el, { text: () => "find my logs", onEdit: s => { got = s; } }).kids;
  kids[1].onclick();
  assert.equal(got, "find my logs");
  assert.equal(A.withDraft("  ", "a"), "a");
  assert.equal(A.withDraft("draft", "a"), "draft\na");
});

test("without the clipboard API, or when it refuses, a selected text box is copied", async () => {
  for (const navigator of [{}, { clipboard: { writeText: async () => { throw new Error("no"); } } }]) {
    const box = el();
    const document = { createElement: () => box, body: el(), execCommand: c => c === "copy" };
    assert.equal(await A.copyText("hello", { navigator, document }), true);
    assert.ok(box.value === "hello" && box.gone);
  }
});
