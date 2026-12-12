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
