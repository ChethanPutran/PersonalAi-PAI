// Settings page model against the REAL schema (dumped by tests/admin/test_settings_ui_model.py via PAI_SCHEMA_JSON).
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fieldsOf, leaves, resolve, parseInput, toInput, effective, defaultFor, isOverridden, buildChange, matches, errorsByPath, showDefault, getAt, sameValue,
  deepMerge, llmProblems, isVisible, shownValues }
  from '../../../src/pai/api/admin/static/js/settings_model.js';

const FILE = process.env.PAI_SCHEMA_JSON;
const real = FILE ? JSON.parse(readFileSync(FILE, 'utf8')) : null;
const needsSchema = { skip: real ? false : 'PAI_SCHEMA_JSON not set (run through pytest)' };

// ---------- the real schema -------------------------------------------------
test('every section of the config appears and every leaf has a usable control', needsSchema, () => {
  const { schema, secret_paths: secrets } = real;
  const tree = fieldsOf(schema, secrets);
  assert.deepEqual(tree.map((s) => s.key), Object.keys(schema.properties));
  const all = tree.flatMap((s) => leaves(s.children));
  assert.ok(all.length > 150, `only ${all.length} settings`);
  for (const f of all) {
    assert.ok(['bool', 'int', 'number', 'string', 'enum', 'choice', 'combo', 'multi', 'list', 'json', 'secret'].includes(f.kind), `${f.path}: ${f.kind}`);
    if (f.kind === 'enum' || f.kind === 'multi') assert.ok(f.options.length > 0, `${f.path} has no options`);
  }
});

test('enum settings are dropdowns with exactly the allowed values', needsSchema, () => {
  const tree = fieldsOf(real.schema, real.secret_paths);
  const byPath = Object.fromEntries(tree.flatMap((s) => leaves(s.children)).map((f) => [f.path, f]));
  assert.equal(byPath['llm_reasoning.planner'].kind, 'enum');
  assert.ok(byPath['llm_reasoning.planner'].options.includes('low'));
  assert.deepEqual(byPath['voice.speech_to_text.provider'].options.sort(), ['airouter', 'auto', 'fake', 'moonshine', 'openai_batch', 'openai_realtime', 'vosk', 'whisper_server']);
  assert.equal(byPath['prompts.guard.mode'] ? byPath['prompts.guard.mode'].kind : 'enum', 'enum');
  assert.equal(byPath['plugins.plugin_artifact_store'].kind, 'enum');
  assert.equal(byPath['devices.allowed_architectures']?.kind ?? 'multi', 'multi');
});

test('the Piper voice is a labelled dropdown that still accepts any other voice name', needsSchema, () => {
  const tree = fieldsOf(real.schema, real.secret_paths);
  const f = Object.fromEntries(tree.flatMap((s) => leaves(s.children)).map((x) => [x.path, x]))['voice.text_to_speech.piper.voice'];
  assert.equal(f.kind, 'choice');
  const ids = f.options.map((o) => o.value);
  assert.ok(ids.includes('en_US-ryan-medium') && ids.includes('en_US-lessac-medium'));
  assert.ok(f.options.every((o) => o.label && /male|female/.test(o.label)));
  assert.equal(parseInput(f, 'en_US-someone-new-medium'), 'en_US-someone-new-medium');   // not limited to the list
  assert.equal(parseInput(f, 'en_US-ryan-high'), 'en_US-ryan-high');
  assert.equal(toInput(f, 'en_US-ryan-high'), 'en_US-ryan-high');
});

test('a setting that accepts any model id is a free-text combo with suggestions, not a closed dropdown', () => {
  // no field of the real schema is an open enum any more (models are chosen per route, PAI-LLM-011): the rule still holds
  const schema = { properties: { sec: { type: 'object', title: 'Sec', properties: { model: { enum: ['a/1', 'a/2', 'b/1', 'b/2', 'c/1'], 'x-open-enum': true } } } } };
  const by = Object.fromEntries(fieldsOf(schema, []).flatMap((s) => leaves(s.children)).map((f) => [f.path, f]));
  assert.equal(by['sec.model'].kind, 'combo');
  assert.ok(by['sec.model'].options.length >= 5);
  assert.equal(parseInput(by['sec.model'], 'anthropic/claude-haiku-5.5'), 'anthropic/claude-haiku-5.5');   // not in the list: still valid
  assert.equal(parseInput(by['sec.model'], ''), '');                                                       // the server validates the id
});

test('booleans, bounded numbers, lists and free-form maps get the right controls', needsSchema, () => {
  const tree = fieldsOf(real.schema, real.secret_paths);
  const by = Object.fromEntries(tree.flatMap((s) => leaves(s.children)).map((f) => [f.path, f]));
  assert.equal(by['admin.history_enabled'].kind, 'bool');
  assert.equal(by['admin.history_retention_days'].kind, 'int');
  assert.equal(by['admin.history_retention_days'].min, 1); assert.equal(by['admin.history_retention_days'].max, 365);
  assert.equal(by['admin.history_retention_days'].default, 7);
  assert.equal(by['llm_routes'].kind, 'json');
  assert.equal(by['llm_pricing'].kind, 'json');
  assert.equal(by['models_file'].kind, 'string');
});

test('secrets are locked, never editable', needsSchema, () => {
  const tree = fieldsOf(real.schema, real.secret_paths);
  const by = Object.fromEntries(tree.flatMap((s) => leaves(s.children)).map((f) => [f.path, f]));
  for (const p of ['redis.password', 'voice.speech_to_text.airouter.api_key']) { assert.equal(by[p].kind, 'secret', p); assert.equal(by[p].secret, true); }
  assert.ok(!Object.keys(by).some((p) => p.startsWith('secrets') || p.startsWith('llm_provider.')));
});

test('the page offers exactly the settings the server will accept', needsSchema, () => {
  const tree = fieldsOf(real.schema, real.secret_paths);
  const paths = tree.flatMap((s) => leaves(s.children)).filter((f) => !f.secret).map((f) => f.path);
  const known = new Set(real.known_paths);
  for (const p of paths) assert.ok(known.has(p), `${p} is shown but the server would refuse it`);
});

// ---------- parsing / values (no schema needed) -----------------------------
const F = (o) => ({ path: 'a.b', label: 'B', kind: 'string', nullable: false, ...o });

test('parseInput: numbers are range-checked, whole numbers enforced, blank handled by nullability', () => {
  const int = F({ kind: 'int', min: 1, max: 365 });
  assert.equal(parseInput(int, '14'), 14);
  assert.throws(() => parseInput(int, '0'), /at least 1/); assert.throws(() => parseInput(int, '366'), /at most 365/);
  assert.throws(() => parseInput(int, '1.5'), /whole number/); assert.throws(() => parseInput(int, 'x'), /not a number/); assert.throws(() => parseInput(int, ''), /required/);
  assert.equal(parseInput({ ...int, nullable: true }, ''), null);
  assert.throws(() => parseInput(F({ kind: 'number', min: 0, minExclusive: true }), '0'), /greater than 0/);
  assert.equal(parseInput(F({ kind: 'number' }), '0.25'), 0.25);
});

test('parseInput: enums only accept their options, lists split on lines or commas, json must parse', () => {
  const e = F({ kind: 'enum', options: ['a', 'b', 3] });
  assert.equal(parseInput(e, 'a'), 'a'); assert.equal(parseInput(e, '3'), 3); assert.throws(() => parseInput(e, 'z'), /one of: a, b, 3/);
  assert.equal(parseInput({ ...e, nullable: true }, ''), null); assert.throws(() => parseInput(e, ''), /choose/);
  assert.deepEqual(parseInput(F({ kind: 'list', itemKind: 'string' }), 'a, b\n c ,'), ['a', 'b', 'c']);
  assert.deepEqual(parseInput(F({ kind: 'list', itemKind: 'integer' }), '1\n2'), [1, 2]); assert.throws(() => parseInput(F({ kind: 'list', itemKind: 'integer' }), '1,x'), /not a number/);
  assert.deepEqual(parseInput(F({ kind: 'json' }), '{"a": 1}'), { a: 1 }); assert.throws(() => parseInput(F({ kind: 'json' }), '{nope'), /not valid JSON/);
  assert.deepEqual(parseInput(F({ kind: 'multi', options: ['x', 'y'] }), ['x']), ['x']); assert.throws(() => parseInput(F({ kind: 'multi', options: ['x'] }), ['q']), /not allowed/);
  assert.equal(parseInput(F({ kind: 'bool' }), true), true); assert.equal(parseInput(F({ kind: 'string', nullable: true }), ''), null);
});

test('toInput is the inverse of parseInput for what the form shows', () => {
  assert.equal(toInput(F({ kind: 'list' }), ['a', 'b']), 'a\nb'); assert.equal(toInput(F({ kind: 'json' }), { a: 1 }), '{\n  "a": 1\n}');
  assert.equal(toInput(F({ kind: 'string' }), null), ''); assert.equal(toInput(F({ kind: 'bool' }), null), false); assert.deepEqual(toInput(F({ kind: 'multi' }), ['x']), ['x']);
});

test('effective / default / overridden: override > config.yaml > built-in default', () => {
  const f = F({ path: 'voice.airouter.voice', default: 'builtin' });
  assert.equal(effective(f, { overrides: { voice: { airouter: { voice: 'o' } } }, base: { voice: { airouter: { voice: 'b' } } } }), 'o');
  assert.equal(effective(f, { overrides: {}, base: { voice: { airouter: { voice: 'b' } } } }), 'b');
  assert.equal(effective(f, { overrides: {}, base: {} }), 'builtin');
  assert.equal(defaultFor(f, { voice: { airouter: { voice: 'b' } } }), 'b'); assert.equal(defaultFor(f, {}), 'builtin');
  assert.ok(isOverridden(f, { voice: { airouter: { voice: 'o' } } })); assert.ok(!isOverridden(f, {}));
  assert.equal(getAt({ a: { b: 0 } }, 'a.b'), 0); assert.equal(getAt({ a: 1 }, 'a.b'), undefined);
});

test('a map setting is config.yaml merged with the saved keys, as the server runs it (dicts merge, lists replace)', () => {
  const f = F({ path: 'llm_routes', default: {} });
  const base = { llm_routes: { chat: { provider: 'local', model: 'q' }, memory_extract: { provider: 'local', model: 'q' } } };
  const overrides = { llm_routes: { chat: { provider: 'airouter', model: 'ling' }, admin_ai: { provider: 'airouter', model: 'ds' } } };
  assert.deepEqual(effective(f, { overrides, base }), {
    chat: { provider: 'airouter', model: 'ling' }, memory_extract: { provider: 'local', model: 'q' }, admin_ai: { provider: 'airouter', model: 'ds' } });
  // a saved key that sets only part of an entry keeps the rest from config.yaml
  assert.deepEqual(effective(f, { overrides: { llm_routes: { chat: { model: 'x' } } }, base }).chat, { provider: 'local', model: 'x' });
  // lists, scalars and null are replaced, never merged
  assert.deepEqual(deepMerge({ a: [1, 2], b: { c: 1 } }, { a: [3], b: null }), { a: [3], b: null });
  assert.equal(effective(F({ path: 'x', default: 1 }), { overrides: { x: 2 }, base: { x: { y: 1 } } }), 2);
  // neither input is changed, and the result shares nothing with them
  const merged = effective(f, { overrides, base });
  merged.memory_extract.model = 'changed';
  assert.equal(base.llm_routes.memory_extract.model, 'q'); assert.equal(overrides.llm_routes.chat.model, 'ling');
});

test('regression: a route only config.yaml defines is not "missing" once other routes are saved (Save stayed disabled)', () => {
  const routes = F({ path: 'llm_routes', default: {} }); const providers = F({ path: 'llm_providers', default: {} });
  const snap = {
    base: { llm_providers: { local: { kind: 'local' }, airouter: { kind: 'airouter' } },
      llm_routes: { admin_ai: { provider: 'local', model: 'q' }, memory_extract: { provider: 'local', model: 'q' } } },
    overrides: { llm_routes: { admin_ai: { provider: 'airouter', model: 'ds' } } },
  };
  assert.deepEqual(llmProblems(effective(providers, snap), effective(routes, snap), ['admin_ai', 'memory_extract']), {});
});

test('buildChange sends only real changes and only resets of saved values', () => {
  const start = { 'a.x': 1, 'a.y': 'k' };
  const overrides = { a: { y: 'k' } };
  assert.deepEqual(buildChange({ 'a.x': 2, 'a.y': 'k' }, new Set(['a.y', 'a.z']), start, overrides), { set: { 'a.x': 2 }, reset: ['a.y'] });
  assert.deepEqual(buildChange({}, new Set(), start, overrides), { set: {}, reset: [] });
  assert.ok(sameValue([1, 2], [1, 2]) && !sameValue({ a: 1 }, { a: 2 }) && sameValue(undefined, null));
});

test('search, defaults text and server errors', () => {
  const f = F({ path: 'voice.airouter.stt_model', label: 'Stt model', description: 'Transcription model id' });
  assert.ok(matches(f, '') && matches(f, 'transcription') && matches(f, 'voice stt') && !matches(f, 'credits'));
  assert.equal(showDefault(F({ kind: 'list' }), ['a', 'b']), 'a, b'); assert.equal(showDefault(F({}), ''), '(empty)'); assert.equal(showDefault(F({}), undefined), 'none');
  assert.equal(showDefault(F({}), null), 'not set');
  assert.deepEqual(errorsByPath([{ path: 'a', message: 'x' }, { path: 'a', message: 'y' }, { path: 'b', message: 'z' }]), { a: ['x', 'y'], b: ['z'] });
});

test('resolve follows refs, nullable unions and keeps sibling defaults', () => {
  const schema = { $defs: { Mode: { enum: ['a', 'b'], type: 'string' } } };
  const r = resolve(schema, { anyOf: [{ $ref: '#/$defs/Mode' }, { type: 'null' }], default: 'a' });
  assert.equal(r.nullable, true); assert.deepEqual(r.node.enum, ['a', 'b']); assert.equal(r.node.default, 'a');
  assert.equal(resolve(schema, { anyOf: [{ type: 'string' }, { type: 'array' }] }).node.__union, true);
});

// ---------- voice: each engine's settings sit with its provider and show only while it is selected ------------------
test('voice engines are grouped per provider and shown only for the selected one', needsSchema, async () => {
  const { isVisible, controllingPaths } = await import('../../../src/pai/api/admin/static/js/settings_model.js');
  const tree = fieldsOf(real.schema, real.secret_paths);
  const voice = tree.find((s) => s.key === 'voice');
  const group = (list, key) => list.find((c) => c.path.endsWith(`.${key}`));
  const stt = group(voice.children, 'speech_to_text'), tts = group(voice.children, 'text_to_speech');
  assert.equal(stt.label, 'Speech-to-text (listening)');
  assert.equal(stt.children[0].path, 'voice.speech_to_text.provider');          // the provider comes first, then its engines
  assert.equal(tts.children[0].path, 'voice.text_to_speech.provider');
  const engines = (g) => g.children.filter((c) => c.kind === 'group').map((c) => c.path.split('.').pop());
  assert.deepEqual(engines(stt).sort(), ['airouter', 'moonshine', 'openai', 'vosk', 'whisper']);
  assert.deepEqual(engines(tts).sort(), ['airouter', 'espeak', 'kokoro', 'openai', 'piper']);

  const state = { 'voice.speech_to_text.provider': 'whisper_server', 'voice.text_to_speech.provider': 'piper' };
  const shown = (g) => engines(g).filter((e) => isVisible(group(g.children, e), (p) => state[p]));
  assert.deepEqual(shown(stt), ['whisper']);
  assert.deepEqual(shown(tts), ['piper']);
  state['voice.speech_to_text.provider'] = 'openai_realtime'; state['voice.text_to_speech.provider'] = 'espeak';
  assert.deepEqual(shown(stt), ['openai']);
  assert.deepEqual(shown(tts), ['espeak']);
  state['voice.speech_to_text.provider'] = 'auto'; state['voice.text_to_speech.provider'] = 'fake';
  assert.deepEqual(shown(stt), []);                                             // auto/fake have no settings of their own
  assert.deepEqual(shown(tts), []);

  const offline = group(voice.children, 'local_models');                       // shared by Vosk and Piper: shown for either
  assert.ok(isVisible(offline, () => 'vosk') && !isVisible(offline, () => 'whisper_server'));
  assert.ok(controllingPaths(voice.children).has('voice.speech_to_text.provider'));

  const all = leaves(voice.children);
  const key = all.find((f) => f.path === 'voice.speech_to_text.openai.api_key');
  assert.equal(key.kind, 'secret');                                             // keys stay in .env, with their own place per engine
  assert.equal(all.find((f) => f.path === 'voice.speech_to_text.airouter.cost_per_minute_usd').label, 'Cost per minute (USD)');
  assert.equal(all.find((f) => f.path === 'voice.text_to_speech.openai.api_base').label, 'API base');
});

test('auto_order is a ranked multi of real providers only, with readiness for the family (PAI-BIP-010)', needsSchema, () => {
  const tree = fieldsOf(real.schema, real.secret_paths);
  const byPath = Object.fromEntries(tree.flatMap((s) => leaves(s.children)).map((f) => [f.path, f]));
  for (const [family, some] of [['maps', 'osm'], ['web_search', 'duckduckgo']]) {
    const order = byPath[`${family}.auto_order`];
    assert.equal(order.kind, 'multi');
    assert.equal(order.ordered, true);
    assert.equal(order.providerFamily, family);
    assert.ok(order.options.includes(some) && !order.options.includes('auto'));
    assert.deepEqual(parseInput(order, [some]), [some]);
    assert.equal(parseInput(order, []), null);                         // nothing chosen = unset: the free default order
    assert.throws(() => parseInput(order, ['auto']), /not allowed/);
    assert.equal(byPath[`${family}.provider`].providerFamily, family);
    assert.ok(byPath[`${family}.provider`].options.includes('auto'));
  }
});

// ---------- orchestration: sub-groups, and settings shown only while they matter
test('orchestration is split into titled groups and shows a strategy only its own settings', needsSchema, () => {
  const section = fieldsOf(real.schema, real.secret_paths).find((s) => s.key === 'orchestration');
  assert.ok(section.children.length >= 8 && section.children.every((g) => g.kind === 'group' && g.titleOnly));
  assert.ok(!section.children.some((g) => g.label === 'Other'));
  const fields = new Map(leaves(section.children).map((f) => [f.path, f]));
  const shown = (set) => {
    const get = shownValues(fields, (path) => (path in set ? set[path] : fields.get(path).default));
    return (name) => isVisible(fields.get(`orchestration.${name}`), get);
  };
  const strategy = (s) => shown({ 'orchestration.planning_strategy': s });
  const table = { single_shot: [false, false], staged: [true, false], hierarchical: [false, true], auto: [true, false] };
  for (const [name, [staged, hier]] of Object.entries(table)) {
    assert.equal(strategy(name)('staged_planning_max_stages'), staged, name);
    assert.equal(strategy(name)('hierarchical_max_steps'), hier, name);
  }
  const mode = (on, m) => shown({ 'orchestration.capability_retrieval': on, 'orchestration.capability_retrieval_mode': m });
  assert.equal(mode(true, 'keywords')('capability_keyword_ranking'), true);
  assert.equal(mode(true, 'keywords')('capability_selector_timeout_seconds'), false);
  assert.equal(mode(true, 'rag_llm_keywords')('capability_rag_families'), true);
  assert.equal(mode(false, 'rag_llm_keywords')('capability_rag_families'), false);   // its decider is hidden too
});

test('settings of other sections about the same thing are shown with the orchestration ones, under their own path', needsSchema, () => {
  const tree = fieldsOf(real.schema, real.secret_paths);
  const section = (key) => tree.find((s) => s.key === key);
  const group = section('orchestration').children.find((g) => g.label === 'Capability retrieval');
  assert.equal(group.children.at(-1).path, 'llm_reasoning.planner_capability_select');
  assert.equal(group.children.at(-1).label, 'Llm reasoning: Planner capability select');
  assert.equal(group.links[0].section, 'llm_routes');
  const all = tree.flatMap((s) => leaves(s.children)).map((f) => f.path);
  assert.equal(new Set(all).size, all.length);                                    // moved, never shown twice
  assert.ok(!leaves(section('llm_reasoning').children).some((f) => f.path === 'llm_reasoning.planner_capability_select'));
  assert.ok(leaves(section('llm_reasoning').children).some((f) => f.path === 'llm_reasoning.chat'));   // the rest stays
  const moved = section('llm_reasoning').movedTo.find((m) => m.group === 'Capability retrieval');
  assert.deepEqual([moved.key, moved.fields.length], ['orchestration', 1]);
  const authorization = section('security').children.find((c) => c.path === 'security.authorization');
  assert.deepEqual(authorization.movedTo.map((m) => [m.group, m.fields.length]),  // a nested section says so itself
    [['Planning strategy', 2], ['Passing results between steps', 3]]);
});

test('a borrowed setting follows the switch it depends on, and keeps the order of its group', needsSchema, () => {
  const tree = fieldsOf(real.schema, real.secret_paths);
  const fields = new Map(tree.flatMap((s) => leaves(s.children)).map((f) => [f.path, f]));
  const shown = (set, path) => isVisible(fields.get(path), shownValues(fields, (p) => (p in set ? set[p] : fields.get(p).default)));
  const items = 'security.authorization.foreach_max_items';
  assert.equal(shown({ 'orchestration.task_references': true, 'orchestration.task_foreach': true }, items), true);
  assert.equal(shown({}, items), false);
  const failures = tree.find((s) => s.key === 'orchestration').children.find((g) => g.label === 'Results and failures').children.map((f) => f.path);
  assert.ok(failures.indexOf('tasks.retry_attempts') < failures.indexOf('orchestration.replan_on_failure'));
});

test('a borrowed path that does not exist is skipped, and one with the same name elsewhere is untouched', () => {
  const schema = { properties: {
    a: { properties: { x: { type: 'integer' } }, 'x-groups': [{ label: 'G', fields: ['x', 'b.y', 'b.gone'] }] },
    b: { properties: { y: { type: 'integer' }, z: { type: 'integer' } } },
  } };
  const [a, b] = fieldsOf(schema);
  assert.deepEqual(leaves(a.children).map((f) => f.path), ['a.x', 'b.y']);
  assert.deepEqual(leaves(b.children).map((f) => f.path), ['b.z']);
});
