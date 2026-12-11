// Plugin Lab (dev only, PAI-PLG-014): drawer with the full manifest, a manual capability test and an LLM test.
// Every call goes to /system/dev/plugins/*, which the server answers 404 unless it is a development server.
import { h, clear } from './dom.js';
import { get, post } from './api.js';
import { btn, statusChip, errorState, modal, callout, copyTextButton, busy, codeBlock } from './ui.js';
import { jsonTree } from './pretty.js';
import { metaRows, capabilityCards, defaultParams, parseParams, runChips, askVerdict, matchesQuery, riskKind } from './plugin_lab_model.js';

const TABS = ['Overview', 'Manifest', 'Capabilities', 'Devices', 'Test', 'Ask AI'];
const LAB = '/system/dev/plugins';

function dl(rows) {
  return h('dl', { class: 'plab-dl' }, rows.flatMap((r) => [h('dt', {}, r.label), h('dd', {}, r.value)]));
}

function paramTable(params) {
  if (!params.length) return h('div', { class: 'faint' }, 'No parameters.');
  return h('table', { class: 'data plab-params' },
    h('thead', {}, h('tr', {}, ['Name', 'Type', 'Required', 'Default', 'Description'].map((c) => h('th', { scope: 'col' }, c)))),
    h('tbody', {}, params.map((p) => h('tr', {},
      h('td', {}, h('code', {}, p.name), p.sensitive ? statusChip('paused', 'sensitive') : null, p.isFile ? statusChip('pending', 'file') : null),
      h('td', {}, p.type, p.enum ? h('div', { class: 'faint' }, p.enum.join(' | ')) : null),
      h('td', {}, p.required ? statusChip('failed', 'required') : 'optional'),
      h('td', {}, p.default === undefined || p.default === null ? '' : h('code', {}, JSON.stringify(p.default))),
      h('td', {}, p.description)))));
}

function capabilityCard(c) {
  return h('details', { class: 'plab-cap' },
    h('summary', {}, h('code', {}, c.id), c.risk ? statusChip(c.riskKind, `${c.risk} risk`) : null,
      c.confirm ? statusChip('paused', 'asks first') : null, ...c.permissions.map((p) => statusChip('pending', p)),
      h('span', { class: 'plab-cap-desc' }, c.description)),
    h('div', { class: 'plab-cap-body' }, paramTable(c.params),
      c.hasOutput ? h('div', {}, h('h4', {}, 'Result shape'), jsonTree(c.output)) : null));
}

function overviewTab(d) {
  const rows = metaRows(d.manifest, d.info);
  const cl = d.info.changelog;
  return h('div', { class: 'stack' },
    d.builtin ? callout('info', 'Built-in plugin: provided by the backend, no manifest file.') : null,
    d.issues.length ? callout('warn', h('b', {}, 'Manifest notes'), h('ul', {}, d.issues.map((i) => h('li', {}, i)))) : null,
    dl(rows),
    cl && cl.summary ? h('div', {}, h('h4', {}, 'Changelog'), h('p', {}, cl.summary),
      ...['features', 'fixes', 'breaking'].filter((k) => (cl[k] || []).length).map((k) => h('div', {}, h('b', {}, k), h('ul', {}, cl[k].map((x) => h('li', {}, x)))))) : null);
}

function manifestTab(d, cards) {
  if (!d.manifest) return callout('info', 'No manifest (built-in plugin).');
  const raw = JSON.stringify(d.manifest, null, 2);
  const view = h('div', { class: 'stack' });
  let showRaw = false; let query = '';
  const search = h('input', { class: 'input', type: 'search', placeholder: 'Filter capabilities or parameters…', 'aria-label': 'Filter capabilities',
    oninput: (e) => { query = e.target.value; paint(); } });
  const toggle = btn('Raw JSON', { size: 'sm', onclick: () => { showRaw = !showRaw; toggle.querySelector('span').textContent = showRaw ? 'Formatted' : 'Raw JSON'; paint(); } });
  function paint() {
    clear(view);
    if (showRaw) { view.append(codeBlock(raw, { cls: 'plab-raw' })); return; }
    const shown = cards.filter((c) => matchesQuery(c, query));
    view.append(h('h4', {}, 'Identity'), dl(metaRows(d.manifest, d.info)),
      h('h4', {}, `Capabilities (${shown.length}/${cards.length})`),
      shown.length ? h('div', { class: 'stack' }, shown.map(capabilityCard)) : h('div', { class: 'faint' }, 'No capability matches.'));
  }
  paint();
  return h('div', { class: 'stack' }, h('div', { class: 'toolbar' }, search, toggle, copyTextButton(() => raw, 'Copy JSON')), view);
}

function devicesTab(d) {
  if (!d.installs.length) return h('div', { class: 'empty-inline' }, d.builtin ? 'Built-in: switched per user, nothing is installed on a device.' : 'Not installed on any device.');
  return h('div', { class: 'table-wrap' }, h('table', { class: 'data' },
    h('thead', {}, h('tr', {}, ['Device', 'Version', 'State', 'Permissions'].map((c) => h('th', { scope: 'col' }, c)))),
    h('tbody', {}, d.installs.map((i) => h('tr', {},
      h('td', {}, h('strong', {}, i.device_name || i.device_id), h('span', { class: 'sub-line' }, h('code', {}, i.device_id)), i.mine ? statusChip('completed', 'yours') : statusChip('pending', 'someone else')),
      h('td', {}, i.version || ''),
      h('td', {}, i.is_installed ? statusChip('completed', 'installed') : statusChip('offline', 'not installed'),
        i.enabled_on_device ? statusChip('enabled') : statusChip('paused', 'disabled'),
        i.connected ? statusChip('running', 'connected') : statusChip('offline', 'offline'),
        i.last_error ? statusChip('failed', i.last_error) : null),
      h('td', {}, Object.keys(i.permissions).length ? Object.entries(i.permissions).map(([k, v]) => statusChip(v === 'granted' ? 'completed' : 'paused', `${k}: ${v}`)) : h('span', { class: 'faint' }, 'not reported')))))));
}

function resultBlock(run) {
  return h('div', { class: 'stack plab-result' },
    h('div', { class: 'row-wrap' }, runChips(run).map((c) => statusChip(c.kind, c.label)),
      run.trace_id ? h('span', { class: 'faint' }, 'trace ', h('code', {}, run.trace_id)) : null),
    ...(run.warnings || []).map((w) => callout('warn', w)),
    run.error ? callout('danger', run.error) : null,
    run.result !== undefined && run.result !== null ? jsonTree(run.result) : null);
}

function testTab(d, cards) {
  if (!cards.length) return h('div', { class: 'empty-inline' }, 'No capabilities.');
  const mine = d.installs.filter((i) => i.mine);
  const capSel = h('select', { class: 'select', 'aria-label': 'Capability' }, cards.map((c) => h('option', { value: c.id }, c.id)));
  const devSel = h('select', { class: 'select', 'aria-label': 'Device' }, h('option', { value: '' }, 'auto (router picks)'),
    mine.map((i) => h('option', { value: i.device_id }, `${i.device_name || i.device_id}${i.connected ? '' : ' (offline)'}`)));
  const area = h('textarea', { class: 'textarea plab-json', rows: 8, spellcheck: 'false', 'aria-label': 'Parameters as JSON' });
  const hint = h('div', { class: 'hint' });
  const out = h('div', {});
  const cap = () => d.capabilities.find((c) => c.id === capSel.value);
  const fill = () => { const c = cap(); area.value = JSON.stringify(defaultParams(c.parameters), null, 2);
    const card = cards.find((x) => x.id === c.id); clear(hint); hint.append(card.description, card.confirm ? ' · asks for approval in the app' : ''); };
  capSel.addEventListener('change', fill); fill();
  const run = btn('Run capability', { variant: 'primary', ic: 'play' });
  run.addEventListener('click', () => busy(run, async () => {
    const parsed = parseParams(area.value);
    clear(out);
    if (!parsed.ok) { out.append(callout('danger', parsed.error)); return; }
    out.append(h('div', { class: 'faint' }, 'Running… (the same checks as chat apply; an approval is given in the app, never here)'));
    try {
      const r = await post(`${LAB}/${encodeURIComponent(d.info.id)}/invoke`, { capability: capSel.value, parameters: parsed.value, device_id: devSel.value || null });
      clear(out); out.append(resultBlock(r));
    } catch (e) { clear(out); out.append(errorState(e)); }
  }));
  const history = h('div', {});
  const loadHistory = async () => {
    try {
      const { runs } = await get(`${LAB}/runs`);
      clear(history);
      const mineRuns = runs.filter((r) => r.plugin_id === d.info.id).slice(0, 8);
      if (mineRuns.length) history.append(h('h4', {}, 'Recent runs'), h('ul', { class: 'plab-history' }, mineRuns.map((r) => h('li', {},
        statusChip(r.status === 'completed' ? 'completed' : r.status === 'waiting' ? 'paused' : 'failed', r.status), h('code', {}, r.capability), ` ${Math.round(r.duration_ms)} ms `,
        btn('Reuse', { size: 'sm', variant: 'ghost', onclick: () => { capSel.value = r.capability; area.value = JSON.stringify(r.parameters, null, 2); } })))));
    } catch { /* history is a convenience */ }
  };
  loadHistory();
  run.addEventListener('click', () => setTimeout(loadHistory, 1500));
  return h('div', { class: 'stack' },
    callout('warn', 'Dev tool: this runs the real capability on a real device you own, through the normal authorization and confirmation path.'),
    h('div', { class: 'field' }, h('label', {}, 'Capability'), capSel, hint), h('div', { class: 'field' }, h('label', {}, 'Device'), devSel),
    h('div', { class: 'field' }, h('label', {}, 'Parameters (JSON, generated from the schema)'), area),
    h('div', { class: 'row-wrap' }, run), out, history);
}

function askTab(d) {
  const prompt = h('textarea', { class: 'textarea', rows: 3, 'aria-label': 'What to ask', placeholder: `e.g. a request that should use ${d.info.name}` });
  const expected = h('select', { class: 'select', 'aria-label': 'Expected capability' }, h('option', { value: '' }, 'no expectation'),
    d.capabilities.map((c) => h('option', { value: c.id }, c.id)));
  const restrict = h('input', { type: 'checkbox', id: 'plab-restrict', checked: true });
  const planOnly = h('input', { type: 'checkbox', id: 'plab-plan', checked: true });
  const out = h('div', {});
  const go = btn('Ask the LLM', { variant: 'primary', ic: 'chat' });
  go.addEventListener('click', () => busy(go, async () => {
    if (!prompt.value.trim()) return;
    clear(out); out.append(h('div', { class: 'faint' }, planOnly.checked ? 'Planning…' : 'Running…'));
    try {
      const r = await post(`${LAB}/ask`, { prompt: prompt.value, plugin_id: d.info.id, restrict: restrict.checked, plan_only: planOnly.checked, expected_capability: expected.value || null });
      clear(out);
      out.append(h('div', { class: 'stack' },
        h('div', { class: 'row-wrap' }, askVerdict(r).map((v) => statusChip(v.kind, v.text)), h('span', { class: 'faint' }, `${Math.round(r.duration_ms)} ms`)),
        r.plan ? h('div', {}, h('h4', {}, 'Plan'), (r.plan.verification_issues || []).length ? callout('warn', r.plan.verification_issues.join('; ')) : null,
          h('ol', { class: 'plab-plan' }, r.plan.tasks.map((t) => h('li', {}, h('code', {}, t.capability), t.depends_on.length ? h('span', { class: 'faint' }, ` after ${t.depends_on.join(', ')}`) : null, jsonTree(t.parameters))))) : null,
        r.steps ? h('div', {}, h('h4', {}, 'Steps'), h('ul', {}, r.steps.map((s) => h('li', {}, h('code', {}, s.capability), ' ', statusChip(s.status === 'completed' ? 'completed' : 'failed', s.status || '?'))))) : null,
        r.reply ? h('div', {}, h('h4', {}, 'Reply'), h('p', { class: 'plab-reply' }, r.reply)) : null,
        r.trace_id ? h('div', { class: 'faint' }, 'trace ', h('code', {}, r.trace_id)) : null));
    } catch (e) { clear(out); out.append(errorState(e)); }
  }));
  return h('div', { class: 'stack' },
    callout('info', 'Plan only shows what the planner would do and runs nothing. Un-tick it to run for real (asks for approval in the app as usual; model calls count towards your usage limit).'),
    h('div', { class: 'field' }, h('label', {}, 'Request'), prompt), h('div', { class: 'field' }, h('label', {}, 'Expected capability'), expected),
    h('label', { class: 'check', for: 'plab-restrict' }, restrict, 'Tell the planner to use only this plugin (a hint; the verdict shows what it really chose)'),
    h('label', { class: 'check', for: 'plab-plan' }, planOnly, 'Plan only (do not execute)'),
    h('div', { class: 'row-wrap' }, go), out);
}

/** Open the Plugin Lab for one plugin id. */
export async function openPluginLab(pluginId, title) {
  const body = h('div', { class: 'plab' }, h('div', { class: 'empty-inline', role: 'status' }, 'Loading…'));
  const m = modal({ title: title || pluginId, body, wide: true, actions: [btn('Close', { onclick: () => m.close() })] });
  m.el.classList.add('plab-dialog');
  let d;
  try { d = await get(`${LAB}/${encodeURIComponent(pluginId)}`); } catch (e) { clear(body); body.append(errorState(e)); return; }
  const cards = capabilityCards(d.capabilities);
  const panels = { Overview: () => overviewTab(d), Manifest: () => manifestTab(d, cards), Capabilities: () => h('div', { class: 'stack' }, cards.map(capabilityCard)),
    Devices: () => devicesTab(d), Test: () => testTab(d, cards), 'Ask AI': () => askTab(d) };
  const panel = h('div', { class: 'plab-panel', role: 'tabpanel' });
  const tabs = h('div', { class: 'tabs', role: 'tablist' });
  const show = (name) => {
    for (const t of tabs.children) t.setAttribute('aria-selected', String(t.dataset.name === name));
    clear(panel); panel.append(panels[name]());
  };
  for (const name of TABS) tabs.append(h('button', { class: 'tab', role: 'tab', type: 'button', dataset: { name }, onclick: () => show(name) }, name));
  clear(body); body.append(h('div', { class: 'row-wrap plab-head' }, h('code', {}, d.info.id), statusChip('pending', `v${d.info.version}`),
    d.builtin ? statusChip('running', 'built-in') : null, statusChip('paused', 'dev tool')), tabs, panel);
  show('Overview');
}
export { riskKind };
