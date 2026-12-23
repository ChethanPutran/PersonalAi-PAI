// The To-do section of the web Settings page (src/pai/api/user/todo-settings.js), drawn into a tiny stand-in for the page:
// the headings and due dates, and what adding, ticking, undoing, deleting and turning on send.
import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const section = createRequire(import.meta.url)("../../../src/pai/api/user/todo-settings.js");

/** An element: its attributes and handlers in `a`, its children in `kids`. */
function h(tag, a, ...kids) {
  const el = { tag, a: a || {}, value: "", kids: kids.flat().filter(k => k != null && k !== false), replaceChildren(...next) { el.kids = next; } };
  return el;
}
const all = el => (typeof el === "string" ? [] : [el, ...el.kids.flatMap(all)]);
const text = el => (typeof el === "string" ? el : el.kids.map(text).join(" "));
const button = (box, label) => all(box).find(e => e.tag === "button" && text(e) === label);
const labelled = (box, label) => all(box).find(e => e.a["aria-label"] === label);

const item = (id, title, more) => ({ id, title, note: "", list: "To-do", due: null, overdue: false, remind: false, done: false, ...more });

/** The section on a pretend server holding one open item. */
async function page({ off = false, sure = true } = {}) {
  let items = [item("a/1", "Buy milk")], enabled = !off, refuse = null;
  const sent = [], toasts = [];
  async function api(path, opts = {}) {
    if (!opts.method) {
      if (!enabled) throw Object.assign(new Error("off"), { status: 403 });
      return { items: items.filter(t => String(t.done) === path.split("done=")[1]), lists: ["To-do"] };
    }
    sent.push([opts.method, path, opts.body]);
    if (refuse) { const e = new Error(refuse); refuse = null; throw e; }
    if (path.endsWith("/enable")) enabled = true;
    else if (opts.method === "POST") items.push(item("n", opts.body.title));
    else if (opts.method === "DELETE") items = [];
    else items[0].done = opts.body.done;
  }
  const box = h("div");
  await section.mount(box, { h, api, toast: m => toasts.push(m), confirmDialog: async () => sure, setBusy: (b, busy) => { b.disabled = busy; },
    empty: (title, body) => h("div", {}, title, " ", body) });
  return { box, sent, toasts, refuseNext: why => { refuse = why; } };
}
const add = (box, title, more = {}) => {
  labelled(box, "Add a to-do").value = title;
  for (const [label, value] of Object.entries(more)) labelled(box, label).value = value;
  return all(box).find(e => e.tag === "form").a.onsubmit({ preventDefault() {} });
};

test("due dates keep the digits the server sent, and items go under their heading", () => {
  const now = new Date(2026, 11, 31, 10);
  const label = due => section.dueText(due, now);
  assert.deepEqual([label("2026-12-31T17:00+05:30"), label("2027-01-01"), label("2026-12-30")], ["Today 17:00", "Tomorrow", "Yesterday"]);
  assert.deepEqual([label("2026-12-24"), label("2027-02-03"), label(null)], ["24 Dec", "3 Feb 2027", ""]);
  const groups = section.groupItems([item("1", "a"), item("2", "b", { due: "2026-12-31" }), item("3", "c", { due: "2026-12-31T09:00", overdue: true }),
    item("4", "d", { due: "2027-01-01" })], now);
  assert.deepEqual(groups.map(([name, list]) => name + ":" + list[0].title), ["Overdue:c", "Today:b", "Later:d", "No date:a"]);
});

test("adding sends only what was filled in; a refusal keeps the text", async () => {
  const { box, sent, toasts, refuseNext } = await page();
  await add(box, "  ");
  assert.deepEqual(sent, []);
  refuseNext("Too many.");
  await add(box, "Eggs");
  assert.deepEqual(toasts, ["Too many."]);
  assert.equal(labelled(box, "Add a to-do").value, "Eggs");
  await add(box, " Eggs ", { "Due day (optional)": "2027-01-02", "List (optional)": "Shopping" });
  assert.deepEqual(sent.slice(1), [["POST", "/todos", { title: "Eggs", due: "2027-01-02", list: "Shopping" }]]);
  assert.match(text(box), /Eggs/);
});

test("a tick can be undone, and shows under Done", async () => {
  const { box, sent } = await page();
  await labelled(box, "Tick off Buy milk").a.onchange();
  assert.match(text(box), /Done: Buy milk Undo/);
  assert.equal(labelled(box, "Tick off Buy milk"), undefined);
  await button(box, "Undo").a.onclick();
  assert.ok(labelled(box, "Tick off Buy milk"));
  assert.equal(button(box, "Undo"), undefined);
  await labelled(box, "Tick off Buy milk").a.onchange();
  await button(box, "Done").a.onclick();
  assert.ok(labelled(box, "Reopen Buy milk"));
  assert.deepEqual(sent.map(([, path, body]) => [path, body.done]), [["/todos/a%2F1", true], ["/todos/a%2F1", false], ["/todos/a%2F1", true]]);
});

test("a refused tick offers no undo", async () => {
  const { box, toasts, refuseNext } = await page();
  refuseNext("Not now.");
  await labelled(box, "Tick off Buy milk").a.onchange();
  assert.deepEqual(toasts, ["Not now."]);
  assert.equal(button(box, "Undo"), undefined);
});

test("deleting asks first", async () => {
  const no = await page({ sure: false });
  await labelled(no.box, "Delete Buy milk").a.onclick();
  assert.deepEqual(no.sent, []);
  const yes = await page();
  await labelled(yes.box, "Delete Buy milk").a.onclick();
  assert.match(text(yes.box), /Nothing to do/);
});

test("switched off, one button turns it on", async () => {
  const { box, sent } = await page({ off: true });
  assert.match(text(box), /turned off/);
  await button(box, "Turn on To-do").a.onclick();
  assert.deepEqual(sent, [["POST", "/plugins/todo/enable", {}]]);
  assert.match(text(box), /Buy milk/);
});
