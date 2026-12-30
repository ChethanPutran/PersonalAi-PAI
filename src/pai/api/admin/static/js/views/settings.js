// Settings: every configuration setting, rendered from the server's schema (enums as dropdowns, switches for booleans,
// ranges on numbers, defaults with a reset). Saved to config/overrides.yaml (merged over config.yaml); secrets stay in .env.
// "Reload system" applies the saved settings to the RUNNING server without a restart and without touching this page.
import { h, clear } from '../dom.js';
import { isQuiet } from '../look.js';
import { icon } from '../icons.js';
import { get, post, api } from '../api.js';
import { btn, busy, toast, confirmDialog, errorState, pageHead, callout, skeletonRows } from '../ui.js';
import { modelPicker, describe } from '../model_picker.js';
import { fieldsOf, leaves, effective, defaultFor, isOverridden, parseInput, toInput, showDefault, buildChange, matches, errorsByPath, sameValue, getAt, readView, writeView, sectionIcon, isVisible, shownValues, controllingPaths } from '../settings_model.js';
import { readinessChip, readinessByProvider, moveItem, toggleOrdered } from '../providers_model.js';
import { routeGroups, modelOptions, newProviderId, setRoute, llmProblems, routesUsing } from '../settings_model.js';

const RISKY = ['security.', 'api.', 'admin.', 'database.', 'redis.'];

export async function mount(container, ctx) {
  let alive = true;
  let snap = null; let tree = []; let fields = new Map(); let controlPaths = new Set();          // path -> field; settings that decide which sections are shown
  let start = {};                                                  // path -> value the form started from
  let edits = {}; let resets = new Set(); let clientErrors = {}; let serverErrors = {};
  let section = null; let query = ''; let lastReload = null;
  let suggestions = [];                                            // model ids from models.yaml, offered by the open-enum (model) fields
  let models = [];                                                 // the full registry rows (price, context, capabilities) behind the model picker
  let providers = null;                                            // GET /admin/providers: readiness of every maps / web search provider
  let llmCatalog = null;                                           // GET /system/llm/catalog: every route, provider kinds, key status (PAI-LLM-011)

  const page = h('div', { class: 'page settings-page' });
  container.append(page);
  const saveBtn = btn('Save changes', { variant: 'primary', ic: 'check', onclick: () => save() });
  const discardBtn = btn('Discard', { ic: 'close', onclick: () => { edits = {}; resets = new Set(); clientErrors = {}; serverErrors = {}; render(); } });
  const reloadBtn = btn('Reload system', { ic: 'refresh', title: 'Apply the saved settings to the running server (no restart; this page is not affected)', onclick: () => reload() });
  const search = h('input', { class: 'input', id: 'settings-search', type: 'search', placeholder: 'Search settings…', 'aria-label': 'Search settings',
    oninput: (e) => { query = e.target.value.trim(); renderBody(); } });
  const banner = h('div', { class: 'stack', id: 'settings-banner' });
  const body = h('div', { class: 'settings-layout' }, h('div', { class: 'card' }, skeletonRows(6, 3)));
  // Quiet look (board AdminSettings): search and the three buttons sit in the top bar, the description alone above the form.
  const quiet = isQuiet();
  const topActions = quiet ? h('div', { class: 'topbar-actions', id: 'settings-actions' }, search, discardBtn, saveBtn, reloadBtn) : null;
  if (topActions) document.querySelector('.topbar .q-live')?.before(topActions);
  page.append(quiet ? pageHead('Settings', 'Every setting, from the schema the server validates with. Saved values go to config/overrides.yaml and win over config.yaml; secrets stay in .env.')
    : pageHead('Settings', 'Every setting, from the schema the server validates with. Saved values go to config/overrides.yaml and win over config.yaml; secrets stay in .env.',
      search, discardBtn, saveBtn, reloadBtn), banner, body);
  if (topActions && !topActions.isConnected) page.querySelector('.page-head')?.append(topActions);   // no top bar (an old shell): keep them reachable

  // ------------------------------------------------------------------ data
  async function load() {
    try {
      snap = await get('/system/settings');
      try { models = (await get('/system/models')).llm || []; suggestions = models.map((m) => m.name); } catch { models = []; suggestions = []; }     // optional
      try { providers = await get('/admin/providers'); } catch { providers = null; }                                                             // optional: readiness badges
      try { llmCatalog = await get('/system/llm/catalog'); } catch { llmCatalog = null; }                                                        // optional: the route list and key status
      tree = fieldsOf(snap.schema, snap.secret_paths);
      fields = new Map(tree.flatMap((s) => leaves(s.children)).map((f) => [f.path, f]));
      controlPaths = controllingPaths(tree.flatMap((s) => s.children));
      start = {};
      for (const f of fields.values()) if (!f.secret) start[f.path] = effective(f, snap);
      const remembered = !section ? readView(sessionStorage, tree.map((s) => s.key)) : null;      // first load of this view: back where the person was
      if (!section || !tree.some((s) => s.key === section)) section = remembered?.section || tree[0]?.key;
      render();
      if (remembered && remembered.section === section && remembered.scroll) requestAnimationFrame(() => { if (alive) setScroll(remembered.scroll); });
    } catch (e) { clear(body); body.append(h('div', { class: 'card' }, errorState(e, load))); }
  }

  const current = (f) => (f.path in edits ? edits[f.path] : resets.has(f.path) ? defaultFor(f, snap.base) : start[f.path]);
  const dirtyCount = () => Object.keys(edits).length + [...resets].filter((p) => isOverridden(fields.get(p) || { path: p }, snap.overrides)).length;
  const pendingPaths = () => new Set((snap?.pending || []).map((p) => p.path));

  function updateChrome() {
    const n = dirtyCount();
    saveBtn.disabled = n === 0 || Object.keys(clientErrors).length > 0;
    saveBtn.querySelector('span').textContent = n ? `Save ${n} change${n === 1 ? '' : 's'}` : 'Save changes';
    discardBtn.disabled = n === 0;
    reloadBtn.querySelector('span').textContent = (snap?.pending || []).length ? `Reload system (${snap.pending.length} saved)` : 'Reload system';
  }

  /** A model id field: type, pick from suggestions (with price/context), or "Browse by cost". */
  function modelInput({ id, value, options = [], onChange, placeholder = 'type or pick a model id' }) {
    const listId = `${id}-list`;
    const byName = new Map(models.map((m) => [m.name, m]));
    const names = [...new Set([...(options || []).map(String), ...suggestions])];
    const input = h('input', { class: 'input', id, list: listId, value: value ?? '', autocomplete: 'off', spellcheck: 'false',
      placeholder, oninput: (e) => onChange(e.target.value) });
    const datalist = h('datalist', { id: listId }, names.map((n) => h('option', { value: n }, byName.has(n) ? describe(byName.get(n)) : '')));
    if (!models.length) return h('div', { class: 'combo' }, input, datalist);
    let picker = null;
    const toggle = btn('Browse by cost', { ic: 'search', title: 'Compare every model by input / output / total price and context size', onclick: () => {
      if (picker) { picker.remove(); picker = null; toggle.setAttribute('aria-expanded', 'false'); return; }
      picker = modelPicker({ models, getCurrent: () => String(input.value), onPick: (name) => { input.value = name; onChange(name); } });
      wrap.append(picker); toggle.setAttribute('aria-expanded', 'true');
    } });
    toggle.setAttribute('aria-expanded', 'false');
    const wrap = h('div', { class: 'combo-wrap' }, h('div', { class: 'combo' }, input, toggle), datalist);
    return wrap;
  }

  // ------------------------------------------------------------------ LLM providers and routes (design PAI-LLM-011)
  const GROUP_LABELS = { general: 'General', planning: 'Planning', chat: 'Chat', agents: 'Agents', tools: 'Tools', admin: 'Admin', unknown: 'Not in the catalogue' };
  const llmProviders = () => { const v = valueNow('llm_providers'); return v && typeof v === 'object' ? v : {}; };
  const llmRoutes = () => { const v = valueNow('llm_routes'); return v && typeof v === 'object' ? v : {}; };
  const kindInfo = (kind) => (llmCatalog?.kinds || []).find((k) => k.kind === kind) || null;
  const keyInfo = (id) => (llmCatalog?.providers || []).find((p) => p.id === id) || null;

  /** Problems across the two settings (a route on a removed or turned-off provider ...): shown on the field and block Save. */
  function checkLlm() {
    const names = (llmCatalog?.routes || []).map((r) => r.name);
    const problems = llmProblems(llmProviders(), llmRoutes(), names);
    const by = { llm_providers: [], llm_routes: [] };
    for (const [path, msg] of Object.entries(problems)) by[path.split('.')[0]].push(`${path.split('.').slice(1).join('.')}: ${msg}`);
    for (const [root, list] of Object.entries(by)) { if (list.length) clientErrors[root] = list.join('; '); else delete clientErrors[root]; }
  }

  /** llm_providers: one card per provider (a connection: kind, endpoint, key variable, defaults), add and remove. */
  function providersControl(id, cur, onValue) {
    const value = JSON.parse(JSON.stringify(cur && typeof cur === 'object' ? cur : {}));
    const commit = () => { onValue({ ...value }); checkLlm(); renderBody(); };
    const field = (label, input, hint) => h('label', { class: 'llm-field' }, h('span', { class: 'set-desc' }, label), input, hint ? h('span', { class: 'faint' }, hint) : null);
    const num = (pid, key, step) => h('input', { class: 'input', type: 'number', step, value: value[pid][key] ?? '', placeholder: 'default',
      onchange: (e) => { const t = e.target.value.trim(); if (t === '') delete value[pid][key]; else value[pid][key] = Number(t); commit(); } });
    const text = (pid, key, placeholder) => h('input', { class: 'input', value: value[pid][key] ?? '', placeholder, autocomplete: 'off', spellcheck: 'false',
      onchange: (e) => { const t = e.target.value.trim(); if (t === '') value[pid][key] = null; else value[pid][key] = t; commit(); } });
    const cards = Object.keys(value).map((pid) => {
      const p = value[pid]; const k = kindInfo(p.kind); const key = keyInfo(pid); const used = routesUsing(llmRoutes(), pid);
      const keyChip = !k?.needs_key ? h('span', { class: 'chip neutral' }, 'no key needed')
        : !key ? h('span', { class: 'chip pending' }, 'key not checked yet: save, then reopen Settings')
          : key.key_set && key.key_from_legacy ? h('span', { class: 'chip pending' }, `key from the shared LLM_PROVIDER__API_KEY: move it to ${key.api_key_env}`)
          : key.key_set ? h('span', { class: 'chip completed' }, `key set (${key.api_key_env})`) : h('span', { class: 'chip failed' }, `key missing: set ${key.api_key_env} in .env`);
      const remove = btn('Remove', { size: 'sm', ic: 'close', title: used.length ? `Used by ${used.join(', ')}` : 'Remove this provider', onclick: () => {
        if (used.length) { toast(`Move ${used.join(', ')} to another provider first.`, 'error'); return; }
        delete value[pid]; commit();
      } });
      return h('div', { class: 'card llm-provider', id: `${id}-${pid}` },
        h('div', { class: 'card-head' }, h('h4', {}, pid, h('code', { class: 'set-path' }, p.kind)), keyChip,
          h('label', { class: 'switch' }, h('input', { type: 'checkbox', checked: p.enabled !== false, onchange: (e) => { value[pid].enabled = e.target.checked; commit(); } }), h('span', { class: 'knob' }), h('span', { class: 'switch-label' }, p.enabled !== false ? 'on' : 'off')),
          remove),
        h('div', { class: 'llm-grid' },
          field('Kind', h('select', { class: 'select', onchange: (e) => { value[pid].kind = e.target.value; commit(); } },
            (llmCatalog?.kinds || [{ kind: p.kind }]).map((x) => h('option', { value: x.kind, selected: x.kind === p.kind }, x.kind)))),
          field('Base URL', text(pid, 'base_url', k?.default_base_url || 'the vendor SDK default'), 'empty = the kind\'s default endpoint'),
          field('Key variable (.env)', text(pid, 'api_key_env', key?.api_key_env || `LLM_PROVIDERS__${pid.toUpperCase().replace(/-/g, '_')}__API_KEY`), 'the NAME of the variable, never the key'),
          field('Models it serves', h('input', { class: 'input', value: (p.models || []).join(', '), placeholder: 'optional, comma separated',
            onchange: (e) => { value[pid].models = e.target.value.split(',').map((x) => x.trim()).filter(Boolean); commit(); } }), 'offered in the route picker'),
          field('Max tokens', num(pid, 'max_tokens', '1')), field('Temperature', num(pid, 'temperature', '0.1')),
          field('Timeout (s)', num(pid, 'timeout', '1')), field('Retries', num(pid, 'max_retries', '1')),
          p.kind === 'local' ? field('Thinking', h('label', { class: 'switch' }, h('input', { type: 'checkbox', checked: Boolean(p.thinking), onchange: (e) => { value[pid].thinking = e.target.checked; commit(); } }), h('span', { class: 'knob' }), h('span', { class: 'switch-label' }, p.thinking ? 'on' : 'off'))) : null),
        used.length ? h('p', { class: 'faint' }, `Used by: ${used.join(', ')}`) : h('p', { class: 'faint' }, 'No route uses it yet.'));
    });
    const kindSel = h('select', { class: 'select', 'aria-label': 'Kind of the new provider' }, (llmCatalog?.kinds || []).map((x) => h('option', { value: x.kind }, x.kind)));
    const add = btn('Add provider', { ic: 'plus', onclick: () => {
      const kind = kindSel.value; if (!kind) return;
      const pid = newProviderId(value, kind);
      value[pid] = { kind, enabled: true, base_url: null };
      commit(); toast(`Added "${pid}". Fill it in, point routes at it, then Save and Reload system.`, 'info');
    } });
    return h('div', { class: 'llm-providers', id }, ...cards, h('div', { class: 'route-row' }, kindSel, add));
  }

  /** llm_routes: EVERY route of the catalogue, grouped; each picks a provider (by id) and a model on it. */
  function routesControl(id, cur, onValue) {
    if (!llmCatalog) return callout('warning', 'Could not load the route catalogue (GET /system/llm/catalog); reload the page.');
    const value = JSON.parse(JSON.stringify(cur && typeof cur === 'object' ? cur : {}));
    const provs = llmProviders();
    const commit = (next) => { Object.assign(value, next); onValue({ ...value }); checkLlm(); updateChrome(); };
    return h('div', { class: 'routes' }, routeGroups(llmCatalog.routes, value).map(({ group, routes }) => h('div', { class: 'set-group' },
      h('h4', {}, GROUP_LABELS[group] || group),
      routes.map((r) => {
        const t = r.target || { provider: '', model: '' };
        const rid = `${id}-${r.name}`;
        const provSel = h('select', { class: 'select', id: `${rid}-provider`, 'aria-label': `${r.label}: provider`, onchange: (e) => { commit(setRoute(value, r.name, { provider: e.target.value })); renderBody(); } },
          t.provider && !provs[t.provider] ? h('option', { value: t.provider, selected: true }, `${t.provider} (not configured)`) : null,
          !t.provider ? h('option', { value: '' }, '(choose)') : null,
          Object.keys(provs).map((pid) => h('option', { value: pid, selected: pid === t.provider }, `${pid} (${provs[pid].kind})${provs[pid].enabled === false ? ' off' : ''}`)));
        return h('div', { class: 'route-row' },
          h('label', { class: 'set-desc', for: `${rid}-provider` }, r.label, r.needs_tools ? h('span', { class: 'chip info', title: 'the model must support tool use' }, 'tools') : null,
            h('code', { class: 'set-path' }, r.name), h('span', { class: 'faint' }, r.description)),
          provSel,
          modelInput({ id: `${rid}-model`, value: t.model || '', options: modelOptions(provs[t.provider], models), onChange: (v) => commit(setRoute(value, r.name, { model: String(v).trim() })), placeholder: 'model name on that provider' }));
      }))));
  }

  // ------------------------------------------------------------------ one field
  // "Play sample": speaks one voice through the running engine (Piper or Kokoro) (the value in the control, saved or not).
  let sampleAudio = null;
  function sampleButton(getVoice) {
    const b = btn('Play sample', { size: 'sm', ic: 'play', title: 'Hear this voice (downloads it first if needed)' });
    const label = b.querySelector('span');
    b.addEventListener('click', async () => {
      const voice = getVoice();
      if (!voice) { toast('Pick a voice first', 'error'); return; }
      b.disabled = true;
      try {
        for (let i = 0; i < 20; i++) {
          const res = await api('POST', '/admin/test/voice-sample', { body: { voice }, raw: true });
          if (res.status === 202) { label.textContent = 'Getting the voice ready…'; await new Promise((r) => setTimeout(r, 2500)); continue; }
          if (sampleAudio) sampleAudio.pause();
          sampleAudio = new Audio(URL.createObjectURL(await res.blob()));
          await sampleAudio.play();
          return;
        }
        toast('The voice is still downloading. Try again in a minute.', 'error');
      } catch (e) { toast(e.message || 'Could not play the sample', 'error'); }
      finally { b.disabled = false; label.textContent = 'Play sample'; }
    });
    return b;
  }

  function control(f) {
    const id = `set-${f.path.replace(/[^a-z0-9]/gi, '-')}`;
    const cur = current(f);
    const onValue = (raw) => {
      try {
        const value = parseInput(f, raw);
        delete clientErrors[f.path];
        resets.delete(f.path);
        if (sameValue(value, start[f.path])) delete edits[f.path]; else edits[f.path] = value;
      } catch (e) { clientErrors[f.path] = e.message; }
      updateRow(f);
      if (controlPaths.has(f.path)) renderBody();                  // e.g. choosing another provider swaps the sections shown under it
    };
    if (f.kind === 'secret') {
      return h('div', { class: 'secret-box' }, icon('lock'), h('input', { class: 'input', id, disabled: true, value: '••••••••', 'aria-label': `${f.label} (secret)` }),
        h('span', { class: 'faint' }, 'Secrets live in .env and are never shown or saved here'));
    }
    if (f.kind === 'enum') {
      const known = f.options.map(String);
      const orphan = cur !== undefined && cur !== null && cur !== '' && !known.includes(String(cur));      // never show a different value than the real one
      return h('select', { class: 'select', id, onchange: (e) => onValue(e.target.value) },
        f.nullable || cur === undefined || cur === null ? h('option', { value: '' }, '(not set)') : null,
        orphan ? h('option', { value: String(cur), selected: true }, `${cur} (current)`) : null,
        f.options.map((o) => h('option', { value: String(o), selected: String(o) === String(cur) }, String(o))));
    }
    if (f.kind === 'choice') {
      const CUSTOM = '__custom__', known = f.options.map((o) => String(o.value));
      const curS = cur === undefined || cur === null ? '' : String(cur);
      const orphan = curS !== '' && !known.includes(curS);              // never show a different value than the real one
      const text = h('input', { class: 'input', id: `${id}-custom`, value: curS, placeholder: 'a name the provider publishes, e.g. en_US-ryan-medium',
        autocomplete: 'off', spellcheck: 'false', oninput: (e) => onValue(e.target.value) });
      text.hidden = true;
      const sel = h('select', { class: 'select', id, onchange: (e) => {
        if (e.target.value === CUSTOM) { text.hidden = false; text.focus(); } else { text.hidden = true; onValue(e.target.value); } } },
        f.nullable || curS === '' ? h('option', { value: '' }, '(not set)') : null,
        orphan ? h('option', { value: curS, selected: true }, `${curS} (current)`) : null,
        f.options.map((o) => h('option', { value: String(o.value), selected: String(o.value) === curS }, o.label)),
        h('option', { value: CUSTOM }, 'Custom name…'));
      return h('div', { class: 'choice' }, sel, text, f.preview === 'tts' ? sampleButton(() => (text.hidden ? sel.value : text.value)) : null);
    }
    if (f.path === 'llm_providers') return providersControl(id, cur, onValue);
    if (f.path === 'llm_routes') return routesControl(id, cur, onValue);
    if (f.kind === 'combo') return modelInput({ id, value: toInput(f, cur), options: f.options, onChange: onValue });
    if (f.kind === 'bool') {
      return h('label', { class: 'switch', for: id }, h('input', { type: 'checkbox', id, checked: Boolean(cur), onchange: (e) => onValue(e.target.checked) }), h('span', { class: 'knob' }),
        h('span', { class: 'switch-label' }, Boolean(cur) ? 'on' : 'off'));
    }
    if (f.kind === 'multi' && f.ordered) return orderedControl(f, id, cur, onValue);
    if (f.kind === 'multi') {
      const chosen = new Set((toInput(f, cur) || []).map(String));
      return h('div', { class: 'multi', id }, f.options.map((o) => h('label', { class: 'check' },
        h('input', { type: 'checkbox', checked: chosen.has(String(o)), onchange: (e) => { e.target.checked ? chosen.add(String(o)) : chosen.delete(String(o)); onValue([...f.options.map(String)].filter((x) => chosen.has(x))); } }), String(o))));
    }
    if (f.kind === 'list' || f.kind === 'json') {
      return h('textarea', { class: `textarea ${f.kind === 'json' ? 'mono' : ''}`, id, rows: f.kind === 'json' ? 5 : 3, spellcheck: 'false',
        placeholder: f.kind === 'list' ? 'one per line' : '{}', oninput: (e) => onValue(e.target.value) }, toInput(f, cur));
    }
    const attrs = { class: 'input', id, value: toInput(f, cur), autocomplete: 'off', spellcheck: 'false', oninput: (e) => onValue(e.target.value) };
    if (f.kind === 'int' || f.kind === 'number') {
      attrs.type = 'number'; attrs.step = f.kind === 'int' ? '1' : 'any';
      if (f.min !== undefined) attrs.min = String(f.min);
      if (f.max !== undefined) attrs.max = String(f.max);
    } else attrs.type = 'text';
    return h('input', attrs);
  }

  /** One provider's readiness as a chip (state, the safe detail as tooltip); nothing when readiness is not known. */
  function readinessBadge(family, name) {
    if (!providers || !family) return null;
    const row = readinessByProvider(providers, family)[name];
    if (!row) return null;
    const c = readinessChip(row);
    return h('span', { class: `chip ${c.cls}`, title: c.title }, c.label);
  }

  /** `auto_order`: the chosen providers as a ranked list (move up / down, remove), then the others to add. */
  function orderedControl(f, id, cur, onValue) {
    const chosen = (toInput(f, cur) || []).map(String);
    const change = (next) => { onValue(next); renderBody(); };
    const others = f.options.map(String).filter((o) => !chosen.includes(o));
    return h('div', { class: 'ordered', id },
      chosen.length ? h('ol', { class: 'ordered-list' }, chosen.map((o, i) => h('li', { class: 'ordered-item' },
        h('b', {}, o), readinessBadge(f.providerFamily, o),
        h('span', { class: 'ordered-actions' },
          btn('Up', { size: 'sm', title: `Try ${o} earlier`, disabled: i === 0, onclick: () => change(moveItem(chosen, i, -1)) }),
          btn('Down', { size: 'sm', title: `Try ${o} later`, disabled: i === chosen.length - 1, onclick: () => change(moveItem(chosen, i, 1)) }),
          btn('Remove', { size: 'sm', ic: 'close', title: `Do not use ${o}`, onclick: () => change(toggleOrdered(chosen, o, false)) })))))
        : h('div', { class: 'faint' }, 'Not set: the free providers are used, in their default order.'),
      others.length ? h('div', { class: 'multi' }, others.map((o) => h('label', { class: 'check' },
        h('input', { type: 'checkbox', checked: false, onchange: () => change(toggleOrdered(chosen, o, true)) }), o, readinessBadge(f.providerFamily, o)))) : null);
  }

  const rows = new Map();                                          // path -> { root, meta }
  function metaFor(f) {
    const cur = current(f); const def = defaultFor(f, snap.base);
    const pend = pendingPaths();
    const badges = [];
    if (f.path in edits || resets.has(f.path)) badges.push(h('span', { class: 'chip running', title: 'Changed here, not saved yet' }, 'modified'));
    if (isOverridden(f, snap.overrides)) badges.push(h('span', { class: 'chip completed', title: 'Saved in config/overrides.yaml' }, 'saved'));
    if (pend.has(f.path)) badges.push(h('span', { class: 'chip paused', title: 'Saved, but the server is still running the old value (Reload system, or restart if it needs one)' }, 'not running yet'));
    const errs = [...(clientErrors[f.path] ? [clientErrors[f.path]] : []), ...(serverErrors[f.path] || [])];
    const differs = !f.secret && !sameValue(cur, def) && def !== undefined;
    const actions = [];
    if (differs) actions.push(btn('Use default', { size: 'sm', title: `Set to ${showDefault(f, def)}`, onclick: () => useDefault(f) }));
    if (isOverridden(f, snap.overrides) && !resets.has(f.path)) actions.push(btn('Reset', { size: 'sm', ic: 'retry', title: 'Remove the saved value: fall back to config.yaml', onclick: () => stageReset(f) }));
    return h('div', { class: 'set-meta' },
      f.description ? h('div', { class: 'set-desc' }, f.description) : null,
      f.secret ? null : h('div', { class: 'set-default' }, `Default: `, h('code', {}, showDefault(f, def)),
        f.min !== undefined || f.max !== undefined ? h('span', { class: 'faint' }, ` · range ${f.min ?? '…'} to ${f.max ?? '…'}`) : null),
      actions.length ? h('div', { class: 'set-actions' }, actions) : null,
      errs.map((m) => h('div', { class: 'set-err', role: 'alert' }, m)),
      (snap?.warnings || []).filter((w) => w.path === f.path).map((w) => h('div', { class: 'set-warn', role: 'status' }, w.message)),
      f.providerFamily && !f.ordered && providers ? h('div', { class: 'set-readiness' }, h('span', { class: 'faint' }, 'Provider readiness: '),
        (f.options || []).filter((o) => o !== 'auto').map((o) => h('span', { class: 'set-readiness-item' }, String(o), readinessBadge(f.providerFamily, String(o))))) : null,
      h('div', { class: 'set-badges' }, badges));
  }

  function buildRow(f) {
    const meta = metaFor(f);
    const root = h('div', { class: `set-field${f.path in edits ? ' modified' : ''}${f.secret ? ' secret' : ''}`, 'data-path': f.path },
      h('div', { class: 'set-head' }, h('label', { class: 'set-label', for: `set-${f.path.replace(/[^a-z0-9]/gi, '-')}` }, f.label), h('code', { class: 'set-path' }, f.path)),
      control(f), meta);
    rows.set(f.path, { root, meta });
    return root;
  }
  function updateRow(f) {                                          // refresh badges/errors/defaults without rebuilding the input (keeps focus)
    const r = rows.get(f.path);
    if (r) { const next = metaFor(f); r.meta.replaceWith(next); r.meta = next; r.root.classList.toggle('modified', f.path in edits || resets.has(f.path)); }
    updateChrome(); renderNav();
  }

  function useDefault(f) {
    const def = defaultFor(f, snap.base);
    resets.delete(f.path); delete clientErrors[f.path];
    if (sameValue(def, start[f.path])) delete edits[f.path]; else edits[f.path] = def;
    renderBody(); updateChrome(); renderNav();
  }
  function stageReset(f) { resets.add(f.path); delete edits[f.path]; delete clientErrors[f.path]; renderBody(); updateChrome(); renderNav(); }

  // ------------------------------------------------------------------ layout
  const nav = h('nav', { class: 'set-nav', 'aria-label': 'Settings sections' });
  const content = h('div', { class: 'card set-content', id: 'settings-content' });

  function sectionCounts(s) {
    const paths = leaves(s.children).map((f) => f.path);
    const mod = paths.filter((p) => p in edits || resets.has(p)).length;
    const saved = paths.filter((p) => isOverridden({ path: p }, snap.overrides)).length;
    return { mod, saved };
  }
  function renderNav() {
    const navLeft = nav.scrollLeft;                                // the tab row scrolls on its own: rebuilding it must not reset it
    clear(nav);
    for (const s of tree) {
      const { mod, saved } = sectionCounts(s);
      nav.append(h('button', { class: 'set-nav-item', type: 'button', 'aria-current': String(section === s.key), 'data-section': s.key, onclick: () => openSection(s.key) },
        icon(sectionIcon(s.key)), h('span', { class: 'set-nav-label' }, s.label), mod ? h('span', { class: 'badge hot' }, String(mod)) : saved ? h('span', { class: 'badge' }, String(saved)) : null));
    }
    nav.scrollLeft = navLeft;
    const cur = nav.querySelector('[aria-current="true"]');          // keep the open tab in view without moving the page
    if (cur) { if (cur.offsetLeft < nav.scrollLeft) nav.scrollLeft = cur.offsetLeft - 8; else if (cur.offsetLeft + cur.offsetWidth > nav.scrollLeft + nav.clientWidth) nav.scrollLeft = cur.offsetLeft + cur.offsetWidth - nav.clientWidth + 8; }
  }

  /** The value a setting has right now (edited, else saved, else default): what a section's `x-visible-when` looks at. */
  const valueNow = (path) => { const f = fields.get(path); return f ? current(f) : undefined; };
  const conditionValue = (path) => shownValues(fields, valueNow)(path);
  function openSection(key) {
    const switched = section !== key; section = key;
    renderBody(); if (switched) revealContent(); renderNav(); rememberView();
  }
  const sectionLink = (key, label) => btn(label, { size: 'sm', onclick: () => openSection(key) });
  /** Under a group: links to sections that hold something it cannot show. Under a section: where its moved settings are. */
  function pointers(node) {
    if (query) return [];
    return [
      ...(node.links || []).filter((l) => tree.some((s) => s.key === l.section)).map((l) => h('div', { class: 'set-pointer' }, h('span', { class: 'faint' }, l.text), sectionLink(l.section, `Open ${tree.find((s) => s.key === l.section).label}`))),
      ...(node.movedTo || []).map((m) => h('div', { class: 'set-pointer' }, h('span', { class: 'faint' }, `${m.fields.join(', ')}: shown under ${m.label}, ${m.group}`), sectionLink(m.key, `Open ${m.label}`))),
    ];
  }
  function renderGroup(children, depth) {
    const out = [];
    for (const c of children) {
      // a section that belongs to another provider than the selected one is hidden; searching shows it, marked as not in use
      const inactive = !isVisible(c, conditionValue);
      if (inactive && !query) continue;
      if (c.kind === 'group') {
        const inner = [...renderGroup(c.children, depth + 1), ...pointers(c)];
        if (inner.length) out.push(h('div', { class: `set-group${inactive ? ' inactive' : ''}` }, h('h4', {}, c.label, inactive ? h('span', { class: 'faint' }, ' (not used with the current settings)') : null, c.titleOnly ? null : h('code', { class: 'set-path' }, c.path)), c.description ? h('p', { class: 'faint' }, c.description) : null, ...inner));
      } else if (matches(c, query)) out.push(buildRow(c));
    }
    return out;
  }
  function scrollParents(el) {                                     // every scrollable ancestor: rebuilding the form must not throw the user back to the top
    const out = [];
    for (let n = el.parentElement; n; n = n.parentElement) if (n.scrollHeight > n.clientHeight && /auto|scroll/.test(getComputedStyle(n).overflowY)) out.push(n);
    return out;
  }
  /** After switching section: if the card's top is above the visible area, bring it to the top; otherwise leave the view
   *  exactly where it is (the section list is sticky, so the item that was clicked stays under the pointer). */
  function revealContent() {
    if (content.getBoundingClientRect().top < 0) content.scrollIntoView({ block: 'start' });
  }
  const scroller = () => scrollParents(content)[0] || document.scrollingElement;
  function setScroll(top) { const n = scroller(); if (n) n.scrollTop = top; }
  function rememberView() { if (section) writeView(sessionStorage, { section, scroll: scroller()?.scrollTop || 0 }); }

  function renderBody() {
    const saved = scrollParents(content).map((n) => [n, n.scrollTop]);
    renderBodyNow();
    for (const [n, top] of saved) n.scrollTop = top;
  }
  function renderBodyNow() {
    rows.clear(); clear(content);
    if (query) {                                                   // search spans every section
      const hits = tree.flatMap((s) => renderGroup(s.children, 0));
      content.append(h('h3', { class: 'card-title' }, `Search: ${hits.length} match${hits.length === 1 ? '' : 'es'}`), ...(hits.length ? hits : [h('div', { class: 'empty-inline' }, 'No setting matches')]));
      return;
    }
    const s = tree.find((x) => x.key === section);
    if (!s) return;
    content.append(...[h('h3', { class: 'card-title' }, s.label), s.description ? h('p', { class: 'faint' }, s.description) : null, ...renderGroup(s.children, 0), ...pointers(s)].filter(Boolean));   // native append() would write the text "null"
  }

  function renderBanner() {
    clear(banner);
    for (const w of snap?.warnings || []) banner.append(callout('warn', h('div', {}, h('b', {}, `${w.path}: `), w.message)));
    const pend = snap?.pending || [];
    if (pend.length) banner.append(callout('info', h('div', {}, h('b', {}, `${pend.length} saved setting${pend.length === 1 ? '' : 's'} not running yet. `),
      'Use Reload system to apply the ones that can change live (models, prices, voice, credits, history). The rest apply on the next restart. ',
      h('span', { class: 'faint' }, pend.slice(0, 6).map((p) => p.path).join(', ') + (pend.length > 6 ? ' …' : '')))));
    if (lastReload) {
      const r = lastReload;
      banner.append(callout(r.ok ? 'info' : 'danger', h('div', {},
        h('b', {}, r.ok ? 'System reloaded. ' : 'Reload problem. '), r.error ? r.error : null,
        r.unchanged ? 'Nothing had changed. ' : null,
        ...(r.applied || []).map((a) => h('div', {}, `✓ applied live: ${a.group} — ${a.detail}`)),
        ...(r.failed || []).map((f) => h('div', {}, `✗ ${f.group} failed (left as it was): ${f.error}`)),
        (r.restart_required || []).length ? h('div', {}, `↻ needs a restart: ${r.restart_required.join(', ')}`) : null,
        h('div', { class: 'faint' }, 'This admin page and your session were not affected.'))));
    }
  }

  function render() { renderBanner(); clear(body); body.append(nav, content); renderNav(); renderBody(); updateChrome(); }

  // ------------------------------------------------------------------ actions
  async function save() {
    if (Object.keys(clientErrors).length) { toast('Fix the highlighted values first.', 'error'); return; }
    const { set, reset } = buildChange(edits, resets, start, snap.overrides);
    if (!Object.keys(set).length && !reset.length) { toast('Nothing to save.', 'info'); return; }
    const lines = [...Object.entries(set).map(([p, v]) => `${p}: ${showDefault(fields.get(p) || { kind: 'json' }, start[p])} → ${showDefault(fields.get(p) || { kind: 'json' }, v)}`), ...reset.map((p) => `${p}: reset to default`)];
    const risky = [...Object.keys(set), ...reset].some((p) => RISKY.some((r) => p.startsWith(r)));
    const ok = await confirmDialog({ title: `Save ${lines.length} setting${lines.length === 1 ? '' : 's'}?`, danger: risky, confirmLabel: 'Save',
      message: `${lines.slice(0, 8).join('\n')}${lines.length > 8 ? `\n… and ${lines.length - 8} more` : ''}\n\n${risky ? 'Security/API/admin/database settings are included: a wrong value can lock you out after the next restart. ' : ''}Saved to config/overrides.yaml; use Reload system to apply live settings.` });
    if (!ok) return;
    await busy(saveBtn, async () => {
      try {
        snap = await api('PUT', '/system/settings', { body: { set, reset } });
        edits = {}; resets = new Set(); clientErrors = {}; serverErrors = {};
        tree = fieldsOf(snap.schema, snap.secret_paths);
        for (const f of fields.values()) if (!f.secret) start[f.path] = effective(f, snap);
        toast(`Saved ${snap.changed.length} setting${snap.changed.length === 1 ? '' : 's'}.`, 'success');
        render();
      } catch (e) {
        const errs = e.body?.detail?.errors || [];
        serverErrors = errorsByPath(errs);
        toast(errs.length ? `${errs.length} value${errs.length === 1 ? ' was' : 's were'} refused: nothing was saved.` : (e.message || 'Could not save'), 'error');
        renderBody(); updateChrome();
        const first = errs[0]?.path && content.querySelector(`[data-path="${CSS.escape(errs[0].path)}"]`);
        first?.scrollIntoView({ block: 'center' });
      }
    });
  }

  async function reload() {
    const unsaved = dirtyCount();
    const ok = await confirmDialog({ title: 'Reload the system?', confirmLabel: 'Reload',
      message: `Applies the SAVED settings to the running server without a restart: models, prices, voice, credits and history retention change live. Devices, running tasks and this admin page are not interrupted. Settings that need a restart are listed afterwards.${unsaved ? `\n\n${unsaved} unsaved edit${unsaved === 1 ? ' is' : 's are'} not included.` : ''}` });
    if (!ok) return;
    await busy(reloadBtn, async () => {
      try {
        const r = await post('/system/reload');
        lastReload = r;
        if (r.settings) { snap = r.settings; tree = fieldsOf(snap.schema, snap.secret_paths); for (const f of fields.values()) if (!f.secret && !(f.path in edits)) start[f.path] = effective(f, snap); }
        toast(r.ok ? (r.unchanged ? 'Already up to date.' : `Reloaded: ${(r.applied || []).length} applied live, ${(r.restart_required || []).length} need a restart.`) : (r.error || 'Reload had problems.'), r.ok ? 'success' : 'error');
        render();
      } catch (e) { toast(e.message || 'Reload failed', 'error'); }
    });
  }

  await load();
  return { unmount() { rememberView(); alive = false; topActions?.remove(); } };
}
