// Choosing a provider in Settings fills the settings that go with it (pure function: no schema or server needed).
import test from 'node:test';
import assert from 'node:assert/strict';
import { providerPreset, LOCAL_BASE_URL, LOCAL_DEFAULT_MODEL } from '../../../src/pai/api/admin/static/js/settings_model.js';

test('local fills base url, model and the three roles; with no served default in the registry it takes the first local row', () => {
  const p = providerPreset('local', [{ name: 'openai/gpt', provider: 'airouter' }, { name: 'Qwen/X', provider: 'local' }, { name: 'other', provider: 'local' }]);
  assert.deepEqual(p, {
    'llm_provider.base_url': LOCAL_BASE_URL,
    'llm_provider.model_name': 'Qwen/X',
    llm_routes: { planner: 'Qwen/X', chat: 'Qwen/X', agent: 'Qwen/X' },
  });
});

test('local prefers the model the compose service serves, whatever order the registry is in', () => {
  const rows = [{ name: 'Qwen/Qwen3-30B-A3B-GPTQ-Int4', provider: 'local' }, { name: LOCAL_DEFAULT_MODEL, provider: 'local' }, { name: 'qwen3:32b', provider: 'local' }];
  assert.equal(providerPreset('local', rows)['llm_provider.model_name'], LOCAL_DEFAULT_MODEL);
});

test('local falls back to the default model when the registry has no local row (or failed to load)', () => {
  assert.equal(providerPreset('local', [])['llm_provider.model_name'], LOCAL_DEFAULT_MODEL);
  assert.equal(providerPreset('local', undefined)['llm_provider.model_name'], LOCAL_DEFAULT_MODEL);
});

test('other providers have no preset, so nothing is overwritten', () => {
  for (const p of ['airouter', 'openai', 'gemini', 'openrouter', 'kimi', '']) assert.equal(providerPreset(p, []), null);
});

// ---------- the remembered view (section + scroll) ----------
import { readView, writeView, VIEW_KEY } from '../../../src/pai/api/admin/static/js/settings_model.js';
const fake = (init = {}) => { const m = { ...init }; return { getItem: (k) => (k in m ? m[k] : null), setItem: (k, v) => { m[k] = String(v); }, m }; };

test('the section and scroll offset round-trip', () => {
  const st = fake();
  writeView(st, { section: 'llm_routes', scroll: 412.6 });
  assert.deepEqual(readView(st, ['llm_provider', 'llm_routes']), { section: 'llm_routes', scroll: 413 });
});

test('a section that no longer exists, junk and an empty store give null', () => {
  assert.equal(readView(fake(), ['a']), null);
  assert.equal(readView(fake({ [VIEW_KEY]: '{"section":"gone","scroll":5}' }), ['a']), null);
  assert.equal(readView(fake({ [VIEW_KEY]: 'not json' }), ['a']), null);
  assert.equal(readView(fake({ [VIEW_KEY]: '{"section":"a","scroll":-3}' }), ['a']).scroll, 0);
  assert.equal(readView(undefined, ['a']), null);
});

test('storage that throws is ignored', () => {
  const boom = { getItem() { throw new Error('denied'); }, setItem() { throw new Error('full'); } };
  assert.equal(readView(boom, ['a']), null);
  assert.doesNotThrow(() => writeView(boom, { section: 'a', scroll: 1 }));
});

test('every settings section has a tab icon, with a neutral fallback', async () => {
  const { sectionIcon } = await import('../../../src/pai/api/admin/static/js/settings_model.js');
  assert.equal(sectionIcon('voice'), 'mic');
  assert.equal(sectionIcon('llm_provider'), 'chat');
  assert.equal(sectionIcon('something_new'), 'sliders');
});
