import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const prefs = createRequire(import.meta.url)("../../../src/pai/api/user/voice-prefs.js");

const mem = () => { const m = new Map(); return { getItem: k => m.get(k) ?? null, setItem: (k, v) => m.set(k, v) }; };

test("defaults when nothing is stored", () => {
  assert.deepEqual(prefs.load(mem()), { vad_sensitivity: "normal", vad_pause: "normal" });
});
test("saves and loads a choice", () => {
  const s = mem();
  prefs.save({ vad_sensitivity: "high", vad_pause: "relaxed" }, s);
  assert.deepEqual(prefs.load(s), { vad_sensitivity: "high", vad_pause: "relaxed" });
});
test("unknown or corrupt values fall back to normal", () => {
  const s = mem();
  s.setItem(prefs.KEY, "{not json");
  assert.equal(prefs.load(s).vad_pause, "normal");
  assert.deepEqual(prefs.clean({ vad_sensitivity: "max", vad_pause: 3 }), prefs.DEFAULTS);
});
