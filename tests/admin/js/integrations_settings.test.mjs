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
async function page({ connection = null, auth = "token", listError = null, sure = true, blocked = false, canAdd = false, custom = false } = {}) {
  const service = { id: "github", name: "GitHub", auth, description: "Your repositories.", token_help: "Make a token.", connection, custom };
  const sent = [], toasts = [], switches = {}, tabs = [], returns = [];
  async function api(path, opts = {}) {
    if (path === "/integrations") { if (listError) throw listError; return { services: [service], can_add: canAdd }; }
    if (path.endsWith("/tools")) return { tools: TOOLS };
    sent.push([opts.method, path, opts.body]);
    if (path.endsWith("/sign-in")) { if (service.signInError) throw service.signInError; return { url: "https://pai.example/start?ticket=t1" }; }
    if (opts.body && opts.body.token === "bad") throw new Error("GitHub did not accept the token.");
    if (path === "/integrations/custom") { if (opts.body.url !== "https://box.example/mcp") throw new Error("Box cannot be reached."); return; }
    if (path.endsWith("/look-again")) return;
    if (opts.method === "DELETE") service.connection = null;
    else if (!path.includes("/tools/")) service.connection = { id: "c1", status: "active", account: "ana-dev", tools_on: 2, tools_total: 2 };
  }
  const box = h("div");
  await section.mount(box, { h, api, toast: m => toasts.push(m), confirmDialog: async () => sure, openTab: () => {
      if (blocked) return null;
      const tab = { at: null, closed: false, close() { tab.closed = true; }, location: { replace(url) { tab.at = url; } } };
      tabs.push(tab); return tab;
    }, onReturn: run => returns.push(run), setBusy: (b, busy) => { b.disabled = busy; },
    empty: (title, body) => h("div", {}, title, " ", body), sw: (on, label, change) => { switches[label] = change; return h("switch", { on }); } });
  return { box, sent, toasts, switches, service, tabs, comeBack: () => Promise.all(returns.map(run => run())) };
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

test("signing in happens in a new tab, and the section looks again when the user returns", async () => {
  const { box, sent, service, tabs, comeBack } = await page({ auth: "oauth" });
  await button(box, "Connect").a.onclick();
  assert.deepEqual(sent, [["POST", "/integrations/github/sign-in", undefined]]);
  assert.equal(tabs[0].at, "https://pai.example/start?ticket=t1");
  service.connection = { id: "c1", status: "active", account: "ana", tools_on: 2, tools_total: 2 };
  await comeBack();
  assert.match(text(box), /Connected as ana/);
  service.connection.status = "needs_reconnect";
  await comeBack();
  assert.match(text(box), /Connected as ana/, "nothing was started, so nothing is drawn again");
});

test("a sign-in that ended says so; a refusal closes the tab; a blocked tab is explained", async () => {
  const connection = { id: "c1", status: "needs_reconnect", account: "ana", tools_on: 2, tools_total: 2 };
  const ended = await page({ auth: "oauth", connection });
  assert.match(text(ended.box), /Your sign-in there has ended/);
  assert.equal(button(ended.box, "New token"), undefined);
  ended.service.signInError = new Error("This server has no public address yet.");
  await button(ended.box, "Sign in again").a.onclick();
  assert.deepEqual([ended.tabs[0].closed, ended.toasts], [true, ["This server has no public address yet."]]);
  const stopped = await page({ auth: "oauth", blocked: true });
  await button(stopped.box, "Connect").a.onclick();
  assert.match(stopped.toasts[0], /blocked the new tab/);
  assert.deepEqual(stopped.sent, []);
});

test("coming back does not clear a token being pasted", async () => {
  const { box, comeBack } = await page();
  const form = all(box).find(e => e.tag === "form");
  await comeBack();
  assert.equal(all(box).find(e => e.tag === "form"), form);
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
  assert.deepEqual(section.groupTools([{ name: "x", effect: "new" }]).map(g => g[0]), ["Not checked by PAI, always asks"]);
});

test("a server is added by its address, only by those who may, and its reason is shown when it does not answer", async () => {
  assert.equal(button((await page()).box, "Add a server"), undefined);
  const { box, sent } = await page({ canAdd: true });
  const form = all(box).find(e => e.tag === "form" && /starts? switched off/.test(e.kids.map(text).join(" ")));
  assert.ok(form.hidden);
  button(box, "Add a server").a.onclick();
  assert.ok(!form.hidden);
  const [name, url, token] = all(form).filter(e => e.tag === "input");
  const submit = async () => { await form.a.onsubmit({ preventDefault() {} }); await tick(); };
  await submit();
  assert.deepEqual(sent, []);
  name.value = " Box "; url.value = "https://nobody.example/";
  await submit();
  assert.match(text(form), /Box cannot be reached\./);
  url.value = "https://box.example/mcp"; token.value = "secret";
  await submit();
  assert.deepEqual(sent.map(s => s[2]), [{ name: "Box", url: "https://nobody.example/" }, { name: "Box", url: "https://box.example/mcp", token: "secret" }]);
});

test("a server the user added says that nobody checked it, and can be asked for new actions", async () => {
  const { box, sent } = await page({ auth: "none", custom: true, connection: { id: "c9", status: "active", account: "box.example", tools_on: 0, tools_total: 2 } });
  await button(box, "Actions").a.onclick();
  assert.match(text(box), /PAI did not check this server/);
  await button(box, "Look for new actions").a.onclick();
  assert.deepEqual(sent, [["POST", "/integrations/c9/look-again", {}]]);
});
