// A reply stream that died without closing is finished from the saved chat (ISS-0496).
import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const { storedReply, watch, SILENT_MS, GIVE_UP_MS } = createRequire(import.meta.url)("../../../src/pai/api/user/reply-recovery.js");

const u = content => ({ role: "user", content }), a = content => ({ role: "assistant", content });

test("the answer is the one after the newest message with these words", () => {
  assert.equal(storedReply([u("try again"), a("old"), u("try again")], "try again"), null); // still running
  assert.equal(storedReply([u("try again"), a("old"), u(" try again "), a("new")], "try again").content, "new");
  assert.equal(storedReply([u("x"), u("later"), a("for later")], "x"), null); // a newer message answered instead
  assert.equal(storedReply(undefined, "x"), null);
});

function rig(load) {
  const r = { t: 0, loads: 0, got: [], gaveUp: 0 };
  r.w = watch({ manual: true, now: () => r.t, text: "go", load: async () => { r.loads++; return load(r); },
    onReply: m => r.got.push(m.content), onGiveUp: () => r.gaveUp++ });
  return r;
}

test("nothing is asked while the server is heard, then the reply is found once", async () => {
  const r = rig(({ loads }) => loads < 3 ? [u("go")] : [u("go"), a("done")]);
  for (r.t = 0; r.t < SILENT_MS * 3; r.t += 15000) { r.w.alive(); await r.w.tick(); }
  assert.equal(r.loads, 0);
  for (let i = 0; i < 120; i++) { r.t += 1000; await r.w.tick(); }
  assert.deepEqual(r.got, ["done"]);
  assert.equal(r.loads, 3);
});

test("being offline is not the end, and it gives up after a bounded time", async () => {
  const r = rig(() => { throw new Error("offline"); });
  for (r.t = 0; r.t <= GIVE_UP_MS + 5000; r.t += 5000) await r.w.tick();
  assert.equal(r.gaveUp, 1); assert.deepEqual(r.got, []); assert.ok(r.loads > 10);
});

test("a stopped watch reports nothing, even when its last question is answered later", async () => {
  let answer; const r = rig(() => new Promise(done => { answer = done; }));
  r.t = SILENT_MS; const asked = r.w.tick();
  r.w.stop(); answer([u("go"), a("late")]); await asked;
  assert.deepEqual(r.got, []);
});
