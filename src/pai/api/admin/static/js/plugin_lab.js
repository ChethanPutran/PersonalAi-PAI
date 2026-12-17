// Plugin Lab (dev only, PAI-PLG-014): drawer with the full manifest, a manual capability test and an LLM test.
// Every call goes to /system/dev/plugins/*, which the server answers 404 unless it is a development server.
import { h, clear } from './dom.js';
import { api, get, post } from './api.js';
import { btn, statusChip, errorState, modal, callout, copyTextButton, busy, codeBlock } from './ui.js';
import { jsonTree } from './pretty.js';
import { metaRows, capabilityCards, defaultParams, parseParams, runChips, askVerdict, matchesQuery, riskKind,
  isActive, liveChips, canExplain, caseChip, caseExpectation, casesSummary, caseWhy } from './plugin_lab_model.js';
import { diagnosisRows } from './diagnosis.js';
import { isQuiet } from './look.js';
import { pluginMark } from './plugin_mark.js';

const TABS = ['Overview', 'Manifest', 'Capabilities', 'Devices', 'Test', 'Ask AI', 'Cases'];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let closeLab = () => {};          // set by openPluginLab: links that leave the Lab close it first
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

/** "Why did this fail?": the same deterministic diagnosis the Traces tab shows, for this run's trace. */
function whyBlock(run) {
  const holder = h('div', { class: 'plab-why' });
  const go = btn('Why did this fail?', { ic: 'search', size: 'sm', variant: 'ghost', title: 'Explain the failure from what was recorded (no model call)' });
  go.addEventListener('click', () => busy(go, async () => {
    clear(holder);
    try {
      const r = diagnosisRows(await get(`/system/traces/${encodeURIComponent(run.trace_id)}/diagnose`));
      holder.append(h('div', { class: `why-headline why-${r.tone}` }, r.headline), h('div', { class: 'faint' }, 'Confidence: ', r.confidence),
        r.hint ? h('div', {}, h('b', {}, 'Hint: '), r.hint) : null,
        r.evidence.length ? h('ul', { class: 'why-evidence' }, r.evidence.map((e) => h('li', {}, e))) : null,
        r.path.length > 1 ? h('div', { class: 'faint' }, 'Path: ', r.path.map((n, i) => [i ? ' → ' : '', h('code', {}, n)]).flat()) : null,
        r.alternatives.length ? h('details', {}, h('summary', {}, `${r.alternatives.length} other possibilit${r.alternatives.length === 1 ? 'y' : 'ies'}`),
          h('ul', {}, r.alternatives.map((x) => h('li', {}, h('code', {}, x.code), ` (${x.strength}) ${x.message}`)))) : null,
        h('a', { class: 'plab-link', href: `#/graph/${run.trace_id}`, onclick: () => closeLab() }, 'Open the complete graph'));
    } catch (e) {
      holder.append(e.status === 404 ? callout('info', 'No trace was recorded for this run, so there is nothing to diagnose. A request refused before it started leaves none.') : errorState(e));
    }
  }));
  return h('div', { class: 'stack' }, h('div', {}, go), holder);
}

function resultBlock(run) {
  return h('div', { class: 'stack plab-result' },
    h('div', { class: 'row-wrap' }, runChips(run).map((c) => statusChip(c.kind, c.label)),
      run.trace_id ? h('span', { class: 'faint' }, 'trace ', h('code', {}, run.trace_id)) : null),
    ...(run.warnings || []).map((w) => callout('warn', w)),
    run.error ? callout('danger', run.error) : null,
    run.result_hidden ? callout('info', 'This capability marks its result as sensitive: it is not shown here.') : null,
    run.result !== undefined && run.result !== null ? jsonTree(run.result) : null,
    canExplain(run) ? whyBlock(run) : null);
}

function liveBlock(run, onCancel) {
  const cancel = btn('Cancel task', { size: 'sm', variant: 'ghost', ic: 'stop', disabled: !(run.live && run.live.task_id), onclick: onCancel });
  return h('div', { class: 'stack plab-result', 'aria-live': 'polite' },
    h('div', { class: 'row-wrap' }, liveChips(run).map((c) => statusChip(c.kind, c.label))),
    run.live && run.live.waiting_for_approval ? callout('warn', 'This capability asks first. Approve it in the app (never here); this view updates by itself.') : null,
    h('div', {}, cancel));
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
  let polling = 0;
  const paint = (r) => { clear(out); out.append(isActive(r) ? liveBlock(r, () => cancelRun(r)) : resultBlock(r)); };
  async function cancelRun(r) {
    try { await post(`${LAB}/runs/${encodeURIComponent(r.run_id)}/cancel`, {}); } catch (e) { out.prepend(callout('danger', e.message)); }
  }
  run.addEventListener('click', async () => {
    const parsed = parseParams(area.value);
    clear(out);
    if (!parsed.ok) { out.append(callout('danger', parsed.error)); return; }
    run.disabled = true;
    const mine = ++polling;
    try {
      let r = await post(`${LAB}/${encodeURIComponent(d.info.id)}/invoke/start`, { capability: capSel.value, parameters: parsed.value, device_id: devSel.value || null });
      paint(r);
      while (isActive(r) && mine === polling && out.isConnected) {        // live: poll until it ends (or the dialog closes)
        await sleep(700);
        r = await get(`${LAB}/runs/${encodeURIComponent(r.run_id)}`);
        if (mine === polling && out.isConnected) paint(r);
      }
    } catch (e) { clear(out); out.append(errorState(e)); } finally { run.disabled = false; loadHistory(); }
  });
  const history = h('div', {});
  async function loadHistory() {
    try {
      const { runs } = await get(`${LAB}/runs`);
      clear(history);
      const mineRuns = runs.filter((r) => r.plugin_id === d.info.id).slice(0, 8);
      if (mineRuns.length) history.append(h('h4', {}, 'Recent runs'), h('ul', { class: 'plab-history' }, mineRuns.map((r) => h('li', {},
        statusChip(r.status === 'completed' ? 'completed' : r.status === 'waiting' ? 'paused' : 'failed', r.status), h('code', {}, r.capability), ` ${Math.round(r.duration_ms)} ms `,
        btn('Reuse', { size: 'sm', variant: 'ghost', onclick: () => { capSel.value = r.capability; area.value = JSON.stringify(r.parameters, null, 2); } })))));
    } catch { /* history is a convenience */ }
  }
  loadHistory();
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
        r.trace_id ? h('div', { class: 'faint' }, 'trace ', h('code', {}, r.trace_id)) : null,
        saveCaseButton(d, prompt.value, expected.value, restrict.checked)));
    } catch (e) { clear(out); out.append(errorState(e)); }
  }));
  return h('div', { class: 'stack' },
    callout('info', 'Plan only shows what the planner would do and runs nothing. Un-tick it to run for real (asks for approval in the app as usual; model calls count towards your usage limit).'),
    h('div', { class: 'field' }, h('label', {}, 'Request'), prompt), h('div', { class: 'field' }, h('label', {}, 'Expected capability'), expected),
    h('label', { class: 'check', for: 'plab-restrict' }, restrict, 'Only offer this plugin\'s capabilities to the planner (a real filter; without it the verdict shows whether it still picks this plugin)'),
    h('label', { class: 'check', for: 'plab-plan' }, planOnly, 'Plan only (do not execute)'),
    h('div', { class: 'row-wrap' }, go), out);
}

/** Keep this request (and what it should lead to) so it can be re-run as a regression check. */
function saveCaseButton(d, prompt, expected, restrict) {
  const b = btn('Save as test case', { size: 'sm', variant: 'ghost', ic: 'plus' });
  b.addEventListener('click', () => busy(b, async () => {
    try {
      await post(`${LAB}/${encodeURIComponent(d.info.id)}/cases`, { prompt, expected_capability: expected || null, restrict });
      b.querySelector('span').textContent = 'Saved (see the Cases tab)'; b.disabled = true;
    } catch (e) { b.querySelector('span').textContent = e.message || 'Could not save'; }
  }));
  return h('div', {}, b);
}

function casesTab(d) {
  const list = h('div', { class: 'stack' });
  const summary = h('div', {});
  const prompt = h('textarea', { class: 'textarea', rows: 2, 'aria-label': 'Case prompt', placeholder: 'A request that should lead to this plugin' });
  const expected = h('select', { class: 'select', 'aria-label': 'Expected capability' }, h('option', { value: '' }, 'any capability of this plugin'),
    d.capabilities.map((c) => h('option', { value: c.id }, c.id)));
  let cases = [];
  const id = encodeURIComponent(d.info.id);

  async function load() {
    try { cases = (await get(`${LAB}/${id}/cases`)).cases; } catch (e) { clear(list); list.append(errorState(e, load)); return; }
    paint();
  }
  function paint() {
    clear(list);
    if (!cases.length) { list.append(h('div', { class: 'empty-inline' }, 'No saved cases. Add one below, or use "Save as test case" on the Ask AI tab.')); return; }
    list.append(h('ul', { class: 'plab-cases' }, cases.map((c) => {
      const chip = caseChip(c);
      const runOne = btn('Run', { size: 'sm', variant: 'ghost', ic: 'play' });
      runOne.addEventListener('click', () => runCases(runOne, [c.id]));
      const del = btn('', { size: 'sm', variant: 'ghost', ic: 'trash', title: 'Delete this case' });
      del.addEventListener('click', () => busy(del, async () => { try { await api('DELETE', `${LAB}/cases/${encodeURIComponent(c.id)}`); } catch (e) { summary.replaceChildren(callout('danger', e.message)); } await load(); }));
      return h('li', {}, h('div', { class: 'row-wrap' }, statusChip(chip.kind, chip.label), h('strong', {}, c.name), h('span', { class: 'faint' }, caseExpectation(c)),
        c.restrict ? null : statusChip('pending', 'unfiltered'), runOne, del),
        h('div', { class: 'faint plab-case-prompt' }, c.prompt), caseWhy(c) ? h('div', { class: 'plab-case-why' }, caseWhy(c)) : null);
    })));
  }
  async function runCases(button, ids) {
    await busy(button, async () => {
      clear(summary); summary.append(h('div', { class: 'faint' }, 'Planning each case (plan only, nothing executes)…'));
      try {
        const out = await post(`${LAB}/${id}/cases/run`, { case_ids: ids });
        clear(summary); summary.append(statusChip(out.passed === out.total ? 'completed' : 'failed', casesSummary(out)));
      } catch (e) { clear(summary); summary.append(errorState(e)); }
      await load();
    });
  }
  const runAll = btn('Run all cases', { variant: 'primary', ic: 'play' });
  runAll.addEventListener('click', () => runCases(runAll, null));
  const add = btn('Add case', { ic: 'plus' });
  add.addEventListener('click', () => busy(add, async () => {
    if (!prompt.value.trim()) return;
    try { await post(`${LAB}/${id}/cases`, { prompt: prompt.value, expected_capability: expected.value || null, restrict: true }); prompt.value = ''; await load(); }
    catch (e) { summary.replaceChildren(callout('danger', e.message)); }
  }));
  load();
  return h('div', { class: 'stack' },
    callout('info', 'Each case is planned with the real model (plan only; nothing runs) and passes when the planner chose the expected capability and nothing outside this plugin. Re-run after editing a manifest description.'),
    h('div', { class: 'row-wrap' }, runAll, summary), list,
    h('h4', {}, 'New case'), h('div', { class: 'field' }, h('label', {}, 'Request'), prompt), h('div', { class: 'field' }, h('label', {}, 'Should lead to'), expected), h('div', {}, add));
}

/** Open the Plugin Lab for one plugin id. */
export async function openPluginLab(pluginId, title) {
  const body = h('div', { class: 'plab' }, h('div', { class: 'empty-inline', role: 'status' }, 'Loading…'));
  const m = modal({ title: title || pluginId, body, wide: true, actions: [btn('Close', { onclick: () => m.close() })] });
  m.el.classList.add('plab-dialog');
  const quiet = isQuiet();
  if (quiet) m.el.parentElement?.classList.add('plab-scrim');       // quiet look: a sheet docked on the right (board AdminPluginLab)
  closeLab = m.close;
  let d;
  try { d = await get(`${LAB}/${encodeURIComponent(pluginId)}`); } catch (e) { clear(body); body.append(errorState(e)); return; }
  const cards = capabilityCards(d.capabilities);
  const panels = { Overview: () => overviewTab(d), Manifest: () => manifestTab(d, cards), Capabilities: () => h('div', { class: 'stack' }, cards.map(capabilityCard)),
    Devices: () => devicesTab(d), Test: () => testTab(d, cards), 'Ask AI': () => askTab(d), Cases: () => casesTab(d) };
  const panel = h('div', { class: 'plab-panel', role: 'tabpanel' });
  const tabs = h('div', { class: 'tabs', role: 'tablist' });
  const show = (name) => {
    for (const t of tabs.children) t.setAttribute('aria-selected', String(t.dataset.name === name));
    clear(panel); panel.append(panels[name]());
  };
  for (const name of TABS) tabs.append(h('button', { class: 'tab', role: 'tab', type: 'button', dataset: { name }, onclick: () => show(name) }, name));
  clear(body);
  if (quiet) {
    const where = [`v${d.info.version}`, d.builtin ? 'built-in' : `${(d.manifest?.deviceTypes || d.info.deviceTypes || []).join(', ') || 'any'} devices`];
    body.append(h('div', { class: 'plab-qhead' }, pluginMark(d.info.id),
      h('div', { class: 'plab-qtitle' }, h('div', { class: 'plab-qname' }, h('span', {}, d.info.name || title || pluginId), h('span', { class: 'q-badge' }, 'Plugin Lab · dev only')),
        h('div', { class: 'plab-qsub' }, h('code', {}, d.info.id), ` · ${where.join(' · ')}`)),
      btn('', { size: 'sm', ic: 'close', ariaLabel: 'Close the Plugin Lab', title: 'Close', onclick: () => m.close() })), tabs, panel);
  } else {
    body.append(h('div', { class: 'row-wrap plab-head' }, h('code', {}, d.info.id), statusChip('pending', `v${d.info.version}`),
      d.builtin ? statusChip('running', 'built-in') : null, statusChip('paused', 'dev tool')), tabs, panel);
  }
  show('Overview');
}
export { riskKind };
