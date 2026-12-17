import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const { create } = createRequire(import.meta.url)("../../../src/pai/api/user/voice-captions.js");

const puts = changes => changes.filter(c => c.op === "put").map(c => [c.line.speaker, c.line.text, c.line.live]);

test("the user's partial is replaced in place, then settled by the final", () => {
  const c = create();
  assert.deepEqual(puts(c.apply({ type: "transcript.partial", turn_id: "t1", text: "what is" })), [["user", "what is", true]]);
  const ch = c.apply({ type: "transcript.partial", turn_id: "t1", text: "what is the" });
  assert.equal(ch[0].line.key, "user:t1");
  assert.deepEqual(puts(c.apply({ type: "transcript.final", turn_id: "t1", text: "What is the weather?" })), [["user", "What is the weather?", false]]);
  assert.deepEqual(c.apply({ type: "transcript.partial", turn_id: "t1", text: "late" }), []); // already final
});

test("PAI's words stream, settle on done, and late tokens are dropped", () => {
  const c = create();
  c.apply({ type: "assistant.text.delta", turn_id: "t1", response_id: "r1", delta: "It is " });
  assert.deepEqual(puts(c.apply({ type: "assistant.text.delta", turn_id: "t1", response_id: "r1", delta: "sunny." })), [["assistant", "It is sunny.", true]]);
  assert.deepEqual(puts(c.apply({ type: "assistant.text.done", turn_id: "t1", response_id: "r1", text: "It is sunny." })), [["assistant", "It is sunny.", false]]);
  assert.deepEqual(c.apply({ type: "assistant.text.delta", turn_id: "t1", response_id: "r1", delta: " more" }), []);
});

test("echo while speaking is hidden; a barge-in keeps only what was spoken", () => {
  const c = create();
  c.apply({ type: "assistant.text.delta", turn_id: "t1", response_id: "r1", delta: "Once upon a time there was" });
  c.apply({ type: "state", state: "speaking", turn_id: "t1" });
  assert.deepEqual(c.apply({ type: "transcript.partial", turn_id: "t2", text: "once upon" }), []);
  const cut = c.apply({ type: "assistant.interrupted", response_id: "r1", reason: "barge_in", spoken_text: "Once upon" });
  assert.equal(cut[0].line.text, "Once upon");
  assert.equal(cut[0].line.interrupted, true);
  c.apply({ type: "state", state: "listening", turn_id: "t3" });
  assert.deepEqual(puts(c.apply({ type: "transcript.partial", turn_id: "t3", text: "stop" })), [["user", "stop", true]]);
  assert.deepEqual(c.apply({ type: "assistant.text.delta", turn_id: "t1", response_id: "r1", delta: " a dragon" }), []);
});

test("speech that never became a request is removed when the session goes idle or new speech starts", () => {
  const c = create();
  c.apply({ type: "transcript.partial", turn_id: "t1", text: "hmm" });
  assert.deepEqual(c.apply({ type: "state", state: "idle" }), [{ op: "remove", key: "user:t1" }]);
  c.apply({ type: "transcript.partial", turn_id: "t2", text: "uh" });
  assert.deepEqual(c.apply({ type: "speech.started", turn_id: "t3" }), [{ op: "remove", key: "user:t2" }]);
  c.apply({ type: "transcript.partial", turn_id: "t4", text: "noise" });
  assert.deepEqual(c.apply({ type: "transcript.final", turn_id: "t4", text: "" }), [{ op: "remove", key: "user:t4" }]);
});

test("unknown frames and an interruption with nothing streaming change nothing", () => {
  const c = create();
  assert.deepEqual(c.apply({ type: "pong" }), []);
  assert.deepEqual(c.apply(null), []);
  assert.deepEqual(c.apply({ type: "assistant.interrupted", reason: "user" }), []);
});
