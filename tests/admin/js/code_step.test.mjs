// The shared code step of the web sign-in pages (src/pai/api/user/code-step.js), with a tiny fake form.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const SRC = readFileSync(new URL('../../../src/pai/api/user/code-step.js', import.meta.url), 'utf8');

function el() {
  const on = {};
  return { value: '', textContent: '', hidden: false, disabled: false, focus() {}, select() {}, addEventListener(n, f) { on[n] = f; }, fire: (n) => on[n]?.({ preventDefault() {} }) };
}
function setup(answer) {
  const parts = Object.fromEntries(['sub', 'label', 'input', 'submit', 'error', 'swap', 'back'].map((n) => [n, el()]));
  const form = { ...el(), querySelector: (s) => parts[s.match(/"(\w+)"/)[1]] };
  const sent = []; const got = { tokens: [], back: [] }; const window = {};
  const fetch = async (url, o) => { sent.push([url, JSON.parse(o.body)]); return { ok: answer.ok, json: async () => answer.body }; };
  new Function('window', 'fetch', SRC)(window, fetch);
  const step = window.PAICodeStep.mount(form, { onToken: (t) => got.tokens.push(t), onBack: (m) => got.back.push(m) });
  step.ask('ch1');
  return { parts, sent, got };
}
const settle = () => new Promise((r) => setTimeout(r, 5));

test('six digits are sent by themselves with the challenge, and nothing else', async () => {
  const { parts, sent, got } = setup({ ok: true, body: { access_token: 'tok' } });
  parts.input.value = '12345'; parts.input.fire('input'); assert.equal(sent.length, 0);
  parts.input.value = '123456'; parts.input.fire('input'); parts.input.fire('input'); await settle();
  assert.deepEqual(sent, [['/api/v1/auth/login/two-factor', { challenge_token: 'ch1', code: '123456' }]]);
  assert.deepEqual(got.tokens, ['tok']);
});

test('a wrong code stays on the code step; a finished sign-in goes back with the reason', async () => {
  const wrong = setup({ ok: false, body: { detail: 'invalid_code' } });
  wrong.parts.input.value = '123456'; wrong.parts.input.fire('input'); await settle();
  assert.match(wrong.parts.error.textContent, /not right/); assert.deepEqual(wrong.got.back, []);
  assert.equal(wrong.parts.submit.disabled, false);
  const over = setup({ ok: false, body: { detail: 'challenge_expired' } });
  over.parts.input.value = '123456'; over.parts.input.fire('input'); await settle();
  assert.match(over.got.back[0], /Sign in again/);
});

test('a recovery code is not sent while it is being typed', async () => {
  const { parts, sent } = setup({ ok: true, body: { access_token: 't' } });
  parts.swap.fire('click'); assert.equal(parts.label.textContent, 'Recovery code');
  parts.input.value = '1234-567'; parts.input.fire('input'); await settle();
  assert.equal(sent.length, 0);
});
