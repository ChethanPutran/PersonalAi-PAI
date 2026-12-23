// Skills on the web pages: the Settings list (src/pai/api/user/skills-settings.js) and the chat's checklist and checkpoint
// buttons (src/pai/api/user/skill-run.js), drawn into tiny stand-ins for the pages.
import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const section = require("../../../src/pai/api/user/skills-settings.js");
const chat = require("../../../src/pai/api/user/skill-run.js");

/** A Settings element: its attributes and handlers in `a`, its children in `kids`. */
function h(tag, a, ...kids) {
  const el = { tag, a: a || {}, value: "", kids: kids.flat().filter(k => k != null && k !== false), replaceChildren(...next) { el.kids = next; } };
  return el;
}
const all = el => (typeof el === "string" ? [] : [el, ...el.kids.flatMap(all)]);
const text = el => (typeof el === "string" ? el : el.kids.map(text).join(" "));
const labelled = (box, label) => all(box).find(e => e.a["aria-label"] === label);

const skill = (slug, more) => ({ id: "id/" + slug, slug, name: slug, description: "", source: "user", kind: "procedure", enabled: true, needs: [],
  parameters: [], steps: [{}, {}], last_run: null, mostly_fails: false, ...more });

async function page(skills, status) {
  const sent = [], kept = {}; let opened = 0;
  const api = async (path, opts = {}) => {
    if (opts.method) { sent.push([opts.method, path, opts.body]); return {}; }
    if (status) throw Object.assign(new Error("no"), { status });
    return { skills };
  };
  const box = h("div");
  await section.mount(box, { h, api, toast() {}, empty: (title, body) => h("div", {}, title, " ", body), sw: (on, label, act) => h("switch", { "aria-label": label, act }),
    store: { setItem: (k, v) => { kept[k] = v; } }, openChat: () => { opened++; } });
  return { box, sent, handed: () => (opened ? kept[section.HANDOFF_KEY] : null) };
}

test("a value is quoted the way the server splits a command", () => {
  const s = { slug: "report" };
  assert.equal(section.runMessage(s), "/run report");
  assert.equal(section.runMessage(s, { to: "dana", note: "it's two words", empty: " " }), `/run report to=dana 'note=it'"'"'s two words'`);
  assert.equal(section.runMessage(s, { to: "$(x) `y`" }), "/run report 'to=$(x) `y`'");
});

test("the line under a skill says what matters most", () => {
  const line = more => section.statusLine(skill("a", more));
  assert.equal(line(), "2 steps");
  assert.equal(line({ last_run: { status: "failed", current_step: 2 }, mostly_fails: true }), "2 steps · last run: failed at step 2 · fails more often than it works");
  assert.equal(line({ needs: ["docker.ps"] }), "Needs docker.ps");
  assert.equal(line({ enabled: false, needs: ["x"] }), "Switched off");
  assert.match(line({ kind: "guide", steps: [] }), /^Guide/);
});

test("Run hands the message to the chat; values are asked first", async () => {
  const plain = await page([skill("check")]);
  labelled(plain.box, "Run check").a.onclick();
  assert.equal(plain.handed(), "/run check");

  const asks = await page([skill("report", { parameters: [{ name: "to", description: "who gets it", required: true, default: null }, { name: "days", default: "7" }] })]);
  await labelled(asks.box, "Run report").a.onclick();
  assert.equal(asks.handed(), null);
  const to = labelled(asks.box, "who gets it");
  assert.equal(to.required, true); assert.ok(!labelled(asks.box, "days").required);
  to.value = "dana";
  all(asks.box).find(e => e.tag === "form").a.onsubmit({ preventDefault() {} });
  assert.equal(asks.handed(), "/run report to=dana");
});

test("a waiting run is continued; a guide, a switched off skill and one that lacks something have no Run", async () => {
  const { box, handed } = await page([skill("w", { last_run: { status: "waiting" } }), skill("g", { kind: "guide", steps: [] }), skill("o", { enabled: false }),
    skill("n", { needs: ["docker.ps"], source: "builtin" })]);
  assert.deepEqual(["g", "o", "n"].map(s => labelled(box, "Run " + s)), [undefined, undefined, undefined]);
  labelled(box, "Continue w").a.onclick();
  assert.equal(handed(), "/skill continue w");
  assert.match(text(box), /Mine .* From PAI/);
});

test("the switch sends the change; off on the server is said plainly", async () => {
  const { box, sent } = await page([skill("a")]);
  await labelled(box, "Use a").a.act(false);
  assert.deepEqual(sent, [["PUT", "/skills/id%2Fa/enabled", { enabled: false }]]);
  assert.match(text((await page([], 403)).box), /switched off/);
  assert.match(text((await page([])).box), /No skills yet/);
});

/** A chat element, as `el(tag, class, text)` makes it. */
function el(tag, cls, content) {
  const e = { tag, cls, textContent: content ?? "", dataset: {}, kids: [], append(...k) { e.kids.push(...k); }, remove() { e.gone = true; } };
  return e;
}

test("the checklist appears with the run and follows its steps", () => {
  const list = chat.create(el);
  list.step({ step: 1, title: "early", status: "done" });
  assert.equal(list.box.hidden, true, "an ordinary request shows nothing");
  list.run({ name: "Report", steps: [{ step: 1, title: "Look", status: "pending" }, { step: 2, title: "<b>Write</b>", status: "pending" }] });
  list.step({ step: 1, title: "Look", status: "done" });
  list.step({ step: 2, title: "<b>Write</b>", status: "failed", note: "no answer" });
  const [head, one, two] = list.box.kids;
  assert.equal(list.box.hidden, false);
  assert.equal(head.textContent, "Report · 2 of 2 done");
  assert.deepEqual([one.dataset.s, two.dataset.s], ["ok", "bad"]);
  assert.equal(two.kids[1].textContent, "2. <b>Write</b> — no answer", "set as text");
});

test("a checkpoint is answered with a button; Change it only fills the composer", () => {
  const sent = [], wrote = [];
  const row = chat.answers(el, { can_change: true }, { send: m => { sent.push(m); }, write: t => { wrote.push(t); } });
  assert.deepEqual(row.kids.map(b => b.textContent), ["Continue", "Change it", "Stop here"]);
  row.kids[1].onclick();
  assert.deepEqual([wrote, row.gone], [["change it: "], undefined]);
  row.kids[0].onclick();
  assert.deepEqual([sent, row.gone], [["/skill continue"], true]);
  assert.equal(chat.answers(el, { can_change: false }, { send() {}, write() {} }).kids.length, 2);
});
