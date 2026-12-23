// The Integrations section of the web Settings page (src/pai/api/user/integrations-settings.js), drawn into a tiny
// stand-in for the page: what is shown, what is sent, and that a refused token stays with its reason.
import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const section = createRequire(import.meta.url)("../../../src/pai/api/user/integrations-settings.js");

/** An element: its attributes and handlers in `a`, its children in `kids`. */
function h(tag, a, ...kids) {
  const el = { tag, a: a || {}, hidden: !!(a && a.hidden), value: "", attrs: {},
    kids: kids.flat().filter(k => k != null && k !== false),
    replaceChildren(...next) { el.kids = next; }, setAttribute(k, v) { el.attrs[k] = v; },
    set textContent(t) { el.kids = [t]; } };
  return el;
}
const all = el => (typeof el === "string" ? [] : [el, ...el.kids.flatMap(all)]);
const text = el => (typeof el === "string" ? el : el.hidden ? "" : el.kids.map(text).join(" "));
const button = (box, label) => all(box).find(e => e.tag === "button" && text(e) === label);
const tick = () => new Promise(resolve => setTimeout(resolve, 0));

const TOOLS = [{ name: "create_issue", effect: "write", enabled: true, description: "Opens an issue." },
  { name: "list_issues", effect: "read", enabled: true, description: "Lists issues." }];

/** The section on a pretend server where only the token "good" works. */
async function page({ connection = null, auth = "token", listError = null, sure = true } = {}) {
  const service = { id: "github", name: "GitHub", auth, description: "Your repositories.", token_help: "Make a token.", connection };
  const sent = [], toasts = [], switches = {};
  async function api(path, opts = {}) {
    if (path === "/integrations") { if (listError) throw listError; return { services: [service] }; }
    if (path.endsWith("/tools")) return { tools: TOOLS };
    sent.push([opts.method, path, opts.body]);
    if (opts.body && opts.body.token === "bad") throw new Error("GitHub did not accept the token.");
    if (opts.method === "DELETE") service.connection = null;
    else if (!path.includes("/tools/")) service.connection = { id: "c1", status: "active", account: "ana-dev", tools_on: 2, tools_total: 2 };
  }
  const box = h("div");
  await section.mount(box, { h, api, toast: m => toasts.push(m), confirmDialog: async () => sure, setBusy: (b, busy) => { b.disabled = busy; },
    empty: (title, body) => h("div", {}, title, " ", body), sw: (on, label, change) => { switches[label] = change; return h("switch", { on }); } });
  return { box, sent, toasts, switches };
}
async function paste(box, token) {
  const form = all(box).find(e => e.tag === "form");
  all(form).find(e => e.tag === "input").value = token;
  await form.a.onsubmit({ preventDefault() {} });
  await tick();
}

test("a token is asked for, a refused one keeps its reason, a good one connects", async () => {
  const { box, sent } = await page();
  assert.match(text(box), /GitHub.*Your repositories\./);
  assert.doesNotMatch(text(box), /Make a token/);
  button(box, "Connect").a.onclick();
  assert.match(text(box), /Make a token\./);
  assert.equal(all(box).find(e => e.tag === "input").a.type, "password");
  await paste(box, "  ");
  assert.deepEqual(sent, []);
  await paste(box, "bad");
  assert.match(text(box), /GitHub did not accept the token\./);
  await paste(box, " good ");
  assert.match(text(box), /Connected as ana-dev · 2 of 2 actions on/);
  assert.doesNotMatch(JSON.stringify(box), /good/);
  assert.deepEqual(sent.at(-1), ["POST", "/integrations/github/connect", { token: "good" }]);
});

test("a service without a sign-in connects at once", async () => {
  const { box, sent } = await page({ auth: "none" });
  await button(box, "Connect").a.onclick();
  assert.deepEqual(sent, [["POST", "/integrations/github/connect", {}]]);
});

test("actions are switched one by one, looking first; a new token and disconnecting", async () => {
  const { box, sent, switches } = await page({ connection: { id: "c1", status: "needs_reconnect", account: "ana-dev", tools_on: 2, tools_total: 2 } });
  assert.match(text(box), /Needs a new token/);
  await button(box, "Actions").a.onclick();
  assert.match(text(box), /Looks at.*List issues.*Changes, after asking you.*Create issue/);
  await switches["Create issue"](false);
  await paste(box, "good");
  assert.doesNotMatch(text(box), /Needs a new token/);
  await button(box, "Disconnect").a.onclick();
  assert.deepEqual(sent, [["PUT", "/integrations/c1/tools/create_issue", { enabled: false }],
    ["PUT", "/integrations/c1/token", { token: "good" }], ["DELETE", "/integrations/c1", undefined]]);
  assert.ok(button(box, "Connect"));
});

test("nothing is disconnected without a yes", async () => {
  const { box, sent } = await page({ connection: { id: "c1", status: "active", account: "", tools_on: 1, tools_total: 2 }, sure: false });
  assert.match(text(box), /Connected · 1 of 2 actions on/);
  await button(box, "Disconnect").a.onclick();
  assert.deepEqual(sent, []);
});

test("switched off and unreachable read differently", async () => {
  const off = await page({ listError: Object.assign(new Error("no"), { status: 403 }) });
  assert.match(text(off.box), /switched off on this server/);
  const down = await page({ listError: Object.assign(new Error("Can't reach the server."), { status: 0 }) });
  assert.match(text(down.box), /Can't reach the server\./);
});

test("an effect this page does not know is still listed", () => {
  assert.deepEqual(section.groupTools([{ name: "x", effect: "new" }]).map(g => g[0]), ["Other"]);
});
