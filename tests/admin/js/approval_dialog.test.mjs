import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const d = createRequire(import.meta.url)("../../../src/pai/api/user/approval-dialog.js");

const info = (o = {}) => ({ allowed_scopes: ["once", "session", "always"], can_bind_params: true,
  default_binding: { mode: "exact", keys: [] }, required_binding_keys: [], agent_tools: [], ...o });

test("once sends only the scope", () => {
  assert.deepEqual(d.buildBody(info(), "once", true, true), { scope: "once" });
});
test("a scope the server did not offer falls back to once", () => {
  assert.deepEqual(d.buildBody(info({ allowed_scopes: ["once"] }), "always", false, false), { scope: "once" });
  assert.deepEqual(d.buildBody({}, "session", false, false), { scope: "once" });
});
test("remembered approval uses the server's default binding, or 'any' only when chosen", () => {
  assert.deepEqual(d.buildBody(info(), "session", false, false), { scope: "session", binding: { mode: "exact", keys: [] } });
  assert.deepEqual(d.buildBody(info(), "always", true, false), { scope: "always", binding: { mode: "any", keys: [] } });
});
test("required keys are always pinned, 'any' can never be sent for them (shell.exec)", () => {
  const i = info({ required_binding_keys: ["command"] });
  assert.deepEqual(d.buildBody(i, "session", true, false), { scope: "session", binding: { mode: "keys", keys: ["command"] } });
});
test("no binding when the server says parameters cannot be bound", () => {
  assert.deepEqual(d.buildBody(info({ can_bind_params: false }), "session", true, false), { scope: "session" });
});
test("agent tools only with a session approval", () => {
  assert.equal(d.buildBody(info(), "session", false, true).agent_tools, true);
  assert.equal(d.buildBody(info(), "always", false, true).agent_tools, undefined);
});

// ---------- one question for everything a script reads (PAI-ORCH-045, 4.1)
const reading = info({ allowed_scopes: ["once"], places: [
  { id: "1", device_id: "s", device_name: "Cloud", text: "/data/pai/logs" },
  { id: "2", device_id: "l", device_name: "Laptop", text: "/home/amy/Documents" },
  { id: "3", device_id: "s", device_name: "Cloud", text: "logs of containers" }] });

test("the places are grouped by device", () => {
  assert.deepEqual(d.placeGroups(reading), [
    { device: "Cloud", places: [{ id: "1", text: "/data/pai/logs" }, { id: "3", text: "logs of containers" }] },
    { device: "Laptop", places: [{ id: "2", text: "/home/amy/Documents" }] }]);
  assert.deepEqual(d.placeGroups(info()), []);
});
test("the answer names the chosen places, only ones the server asked about, for this run only", () => {
  assert.deepEqual(d.placesBody(reading, ["3", "1"]), { scope: "once", places: ["1", "3"] });
  assert.deepEqual(d.placesBody(reading, ["9"]), { scope: "once", places: [] });
});

// ---------- one question for several steps (PAI-ORCH-045, 4.2)
const step = (id, o = {}) => ({ task_id: id, title: `Step ${id}`, alone: false, confirmation: info({ capability: "files.write" }), ...o });
const open = (id, ...ids) => ({ id, status: "open", items: ids.map(i => step(i)) });

test("every line has an answer, and only the ticked ones are allowed", () => {
  const items = ["a", "b", "c"].map(i => step(i));
  assert.deepEqual(d.groupBody(items, []), { approve: ["a", "b", "c"], decline: [] });
  assert.deepEqual(d.groupBody(items, ["b"]), { approve: ["a", "c"], decline: ["b"] });
  assert.deepEqual(d.groupBody(items, ["a", "b", "c"]), { approve: [], decline: ["a", "b", "c"] });
});
test("what is hard to undo comes first, under its own title", () => {
  const parts = d.groupParts([step("a"), step("b", { alone: true })]);
  assert.deepEqual(parts.map(p => [p.title, p.items.map(i => i.task_id)]), [["Hard to undo", ["b"]], ["Other changes", ["a"]]]);
});
test("a group takes the place of the questions about its steps", () => {
  const q = d.questions();
  assert.equal(q.ask({ task_id: "a" }).task_id, "a");
  assert.equal(q.ask({ task_id: "b" }).task_id, "a", "the one that is shown stays");
  assert.equal(q.group(open("g", "a", "b")).id, "g");
  assert.equal(q.group({ id: "g", status: "answered", items: [] }).task_id, "a", "what was left out of the answer is asked by itself");
  assert.equal(q.done("a").task_id, "b");
  assert.equal(q.done("b"), null);
});
test("a question that is in no group stays on the screen until it is answered", () => {
  const q = d.questions();
  q.ask({ task_id: "shell" });
  assert.equal(q.group(open("g", "a", "b")).task_id, "shell");
  assert.equal(q.done("shell").id, "g");
});
test("a step that was answered elsewhere leaves the group, and the last one ends it", () => {
  const q = d.questions();
  const shown = q.group(open("g", "a", "b"));
  assert.equal(q.done("a"), shown, "the same question, so its dialog stays");
  assert.deepEqual(shown.items.map(i => i.task_id), ["b"]);
  assert.equal(q.done("b"), null);
});
test("the end of another group changes nothing; a new one replaces the old one", () => {
  const q = d.questions();
  q.group(open("g", "a", "b"));
  assert.equal(q.group({ id: "old", status: "expired", items: [] }).id, "g");
  assert.equal(q.group(open("h", "b", "c")).id, "h");
  q.clear();
  assert.equal(q.shown(), null);
});
