// Choosing a provider in Settings fills the settings that go with it (pure function: no schema or server needed).
import test from 'node:test';
import assert from 'node:assert/strict';
import { providerPreset, LOCAL_BASE_URL, LOCAL_DEFAULT_MODEL } from '../../../src/pai/api/admin/static/js/settings_model.js';

test('local fills base url, model and the three roles from the first local row of models.yaml', () => {
  const p = providerPreset('local', [{ name: 'openai/gpt', provider: 'airouter' }, { name: 'Qwen/X', provider: 'local' }, { name: 'other', provider: 'local' }]);
  assert.deepEqual(p, {
    'llm_provider.base_url': LOCAL_BASE_URL,
    'llm_provider.model_name': 'Qwen/X',
    llm_routes: { planner: 'Qwen/X', chat: 'Qwen/X', agent: 'Qwen/X' },
  });
});

test('local falls back to the default model when the registry has no local row (or failed to load)', () => {
  assert.equal(providerPreset('local', [])['llm_provider.model_name'], LOCAL_DEFAULT_MODEL);
  assert.equal(providerPreset('local', undefined)['llm_provider.model_name'], LOCAL_DEFAULT_MODEL);
});

test('other providers have no preset, so nothing is overwritten', () => {
  for (const p of ['airouter', 'openai', 'gemini', 'openrouter', 'kimi', '']) assert.equal(providerPreset(p, []), null);
});
