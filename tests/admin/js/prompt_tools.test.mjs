// Starter goals and fill-in blanks for the web chat page (src/pai/api/user/prompt-tools.js). The rules and the goal list
// mirror the app (frontend/lib/home/prompt_template.dart, starter_goals.dart); the last test keeps the lists in step.
import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";

const tools = createRequire(import.meta.url)("../../../src/pai/api/user/prompt-tools.js");

test("blanks are found in order of first appearance, each name once", () => {
  assert.deepEqual(tools.blanks("Copy {file} to {server}, then check {file} on {server} and {user name}."), ["file", "server", "user name"]);
});

test("text without blanks is unchanged, including JSON-looking braces", () => {
  const text = 'Parse {"a": 1} and {} and { x } and {1st}.';
  assert.deepEqual(tools.blanks(text), []);
  assert.equal(tools.fill(text, {}), text);
});

test("filling replaces every use and trims the value", () => {
  assert.equal(tools.fill("Check {path} then summarize {path} for {who}.", { path: "  /var/log  ", who: "me" }), "Check /var/log then summarize /var/log for me.");
});

test("doubled braces are literal and are not asked for", () => {
  assert.deepEqual(tools.blanks("Write {{name}} literally and greet {name}."), ["name"]);
  assert.equal(tools.fill("Write {{name}} literally and greet {name}.", { name: "Ada" }), "Write {name} literally and greet Ada.");
});

test("a value is never expanded again", () => {
  assert.equal(tools.fill("Say {a} and {b}.", { a: "{b}", b: "x" }), "Say {b} and x.");
});

test("a missing, blank or over-long value gives no result", () => {
  assert.equal(tools.fill("Do {x}.", {}), null);
  assert.equal(tools.fill("Do {x}.", { x: "   " }), null);
  assert.equal(tools.fill("Do {x}.", { x: "a".repeat(tools.MAX_VALUE + 1) }), null);
  assert.notEqual(tools.fill("Do {x}.", { x: "a".repeat(tools.MAX_VALUE) }), null);
});

test("a name starts with a letter and stays within 30 characters", () => {
  assert.deepEqual(tools.blanks("{2fast}"), []);
  assert.equal(tools.blanks("{" + "n".repeat(30) + "}").length, 1);
  assert.equal(tools.blanks("{" + "n".repeat(31) + "}").length, 0);
});

test("split: ready, locked with display names, and device-plugin goals left to the app", () => {
  const out = tools.split(tools.STARTERS, (id) => id === "maps");
  const ready = out.ready.map((g) => g.text);
  assert.ok(ready.includes("Remind me to stretch every day at 5 pm."));
  assert.ok(ready.includes("Find a pharmacy near me that is open now."));
  assert.ok(out.locked.some((x) => x.missing[0] === "Web search"));
  const all = [...out.ready, ...out.locked.map((x) => x.goal)];
  assert.ok(all.every((g) => g.needs.every((id) => tools.BUILTIN.includes(id))), "no device-plugin goal on the web");
  assert.ok(!all.some((g) => g.needs.includes("camera")));
});

test("split: with the online devices' plugin ids, device-plugin goals appear (ISS-0282)", () => {
  const have = new Set(["camera", "system_server"]);
  const out = tools.split(tools.STARTERS, () => true, (id) => have.has(id));
  const ready = out.ready.map((g) => g.text);
  assert.ok(ready.includes("Take a photo with my phone."));
  assert.ok(ready.includes("How much disk space is left on my server?"));
  assert.ok(!ready.includes("List the files in my Downloads folder, newest first."), "no files plugin online");
  assert.ok(!ready.includes("Show the latest commits in my project repository on the server."));
});

test("the goal list is the app's list", () => {
  const dart = readFileSync(new URL("../../../frontend/lib/home/starter_goals.dart", import.meta.url), "utf8");
  const listing = dart.slice(dart.indexOf("const List<StarterGoal> kStarterGoals"));
  const found = [...listing.matchAll(/StarterGoal\(\s*(?:'([^']*)'|"([^"]*)")(?:,\s*needs:\s*\[([^\]]*)\])?\s*\)/g)].map((m) => ({
    text: m[1] ?? m[2],
    needs: (m[3] ?? "").split(",").map((s) => s.trim().replace(/'/g, "")).filter(Boolean),
  }));
  assert.equal(found.length, tools.STARTERS.length);
  assert.deepEqual(found, tools.STARTERS);
});
