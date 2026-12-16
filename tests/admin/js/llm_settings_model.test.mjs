// The LLM providers and routes editor (design PAI-LLM-011): pure functions, no schema or server needed.
import test from 'node:test';
import assert from 'node:assert/strict';
import { routeGroups, modelOptions, newProviderId, setRoute, llmProblems, routesUsing, PROVIDER_ID } from '../../../src/pai/api/admin/static/js/settings_model.js';

const CATALOG = [
  { name: 'default', group: 'general', label: 'Default', description: 'd', needs_tools: false },
  { name: 'planner', group: 'planning', label: 'Plan', description: 'p', needs_tools: true },
  { name: 'planner_outline', group: 'planning', label: 'Outline', description: 'o', needs_tools: true },
  { name: 'chat', group: 'chat', label: 'Reply', description: 'c', needs_tools: false },
];
const PROVIDERS = { airouter: { kind: 'airouter' }, local: { kind: 'local', models: ['Qwen/X'] }, off: { kind: 'openai', enabled: false } };

test('routes are grouped in catalogue order with their targets, and a stray saved route is listed to be removed', () => {
  const g = routeGroups(CATALOG, { planner: { provider: 'local', model: 'Qwen/X' }, old_role: { provider: 'local', model: 'm' } });
  assert.deepEqual(g.map((x) => x.group), ['general', 'planning', 'chat', 'unknown']);
  assert.deepEqual(g[1].routes.map((r) => [r.name, r.target]), [['planner', { provider: 'local', model: 'Qwen/X' }], ['planner_outline', null]]);
  assert.equal(g[3].routes[0].name, 'old_role');
});

test('a provider offers its own models first, then the registry rows of its kind, without duplicates', () => {
  const models = [{ name: 'a/b', provider: 'airouter' }, { name: 'Qwen/X', provider: 'local' }, { name: 'Qwen/Y', provider: 'local' }];
  assert.deepEqual(modelOptions(PROVIDERS.local, models), ['Qwen/X', 'Qwen/Y']);
  assert.deepEqual(modelOptions(PROVIDERS.airouter, models), ['a/b']);
  assert.deepEqual(modelOptions(undefined, models), []);
});

test('a new provider gets the kind as id, then a free numbered one', () => {
  assert.equal(newProviderId({}, 'local'), 'local');
  assert.equal(newProviderId({ local: {}, local_2: {} }, 'local'), 'local_3');
  assert.ok(PROVIDER_ID.test('gpu_box-2') && !PROVIDER_ID.test('Bad Id'));
});

test('setting a route changes only that route and keeps the other field', () => {
  const routes = { chat: { provider: 'airouter', model: 'a/b' } };
  const next = setRoute(routes, 'chat', { provider: 'local' });
  assert.deepEqual(next.chat, { provider: 'local', model: 'a/b' });
  assert.deepEqual(routes.chat, { provider: 'airouter', model: 'a/b' });          // not mutated
  assert.deepEqual(setRoute({}, 'planner', { model: 'x' }).planner, { provider: '', model: 'x' });
});

test('problems: a missing route, an unknown or turned-off provider, an empty model, a bad id', () => {
  const p = llmProblems({ ...PROVIDERS, 'Bad Id': { kind: 'local' } }, {
    default: { provider: 'airouter', model: 'a/b' },
    planner: { provider: 'gone', model: 'x' },
    planner_outline: { provider: 'off', model: 'x' },
    chat: { provider: 'local', model: ' ' },
  }, ['default', 'planner', 'planner_outline', 'chat', 'agent']);
  assert.match(p['llm_routes.planner'], /not configured/);
  assert.match(p['llm_routes.planner_outline'], /turned off/);
  assert.match(p['llm_routes.chat'], /choose a model/);
  assert.match(p['llm_routes.agent'], /every route/);
  assert.ok(p['llm_providers.Bad Id']);
  assert.equal(p['llm_routes.default'], undefined);
});

test('routes that use a provider are found (removing it would break them)', () => {
  assert.deepEqual(routesUsing({ a: { provider: 'local' }, b: { provider: 'airouter' }, c: { provider: 'local' } }, 'local'), ['a', 'c']);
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
  assert.equal(sectionIcon('llm_providers'), 'chat');
  assert.equal(sectionIcon('something_new'), 'sliders');
});
