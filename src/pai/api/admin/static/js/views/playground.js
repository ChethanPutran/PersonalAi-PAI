import { isQuiet } from '../look.js';
import { h, clear } from '../dom.js';
import { icon } from '../icons.js';
import { get, post } from '../api.js';
import { btn, busy, toast, callout, pageHead } from '../ui.js';
import { validateDag, SAMPLE_DAG } from '../validate.js';

export async function mount(container, ctx) {
  let alive = true; let caps = null;
  const page = h('div', { class: 'page' });
  container.append(page);

  try { caps = await get('/admin/capabilities'); }
  catch (e) { page.append(pageHead('Playground', ''), callout('danger', `Could not load capabilities: ${e.message}`)); return { unmount() { alive = false; } }; }
  if (!alive) return { unmount() {} };

  const known = new Set(caps.capabilities.map((c) => c.id));
  const openRun = (rid) => h('a', { href: `#/dags/${rid}` }, 'Watch it live →');

  // ------------------------------------------------------------- 1. goal
  const goal = h('textarea', { class: 'textarea', id: 'goal', rows: 3, placeholder: 'e.g. “Take a photo and save it to my downloads”', maxlength: 2000 });
  const goalOut = h('div', {});
  const runGoal = btn('Run goal', { variant: 'primary', ic: 'play', onclick: () => busy(runGoal, async () => {
    if (!goal.value.trim()) { toast('Type a goal first.', 'error'); return; }
    try { const r = await post('/admin/run/goal', { goal: goal.value.trim() }); clear(goalOut); goalOut.append(callout('info', 'Started — the plan appears as a DAG once planning finishes. ', openRun(r.request_id))); toast('Goal started', 'success'); }
    catch (e) { toast(e.message, 'error', { title: 'Could not start goal' }); }
  }) });
  const goalCard = h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Run a goal'), h('span', { class: 'sub' }, 'natural language → plan → DAG')),
    h('div', { class: 'card-body stack' }, h('div', { class: 'field' }, h('label', { for: 'goal' }, 'What should the assistant do?'), goal),
      h('div', { class: 'row' }, runGoal, h('span', { class: 'hint' }, 'Runs through the real planner, as you (the admin). Tools run on your connected devices.')), goalOut));

  // ------------------------------------------------------------- 2. demos
  const fast = h('input', { type: 'checkbox', id: 'fast', checked: true });
  const demoOut = h('div', {});
  const demos = h('div', { class: 'demo-grid' }, caps.demos.map((d) => {
    const run = btn('Run demo', { ic: 'play', size: 'sm', variant: '', disabled: !caps.test_capabilities_enabled, onclick: () => busy(run, async () => {
      try { const r = await post(`/admin/run/demo/${d.kind}`, {}, { params: { scale: fast.checked ? 0.2 : undefined } }); clear(demoOut); demoOut.append(callout('info', `“${d.title}” started. `, openRun(r.request_id))); }
      catch (e) { toast(e.message, 'error', { title: 'Demo failed to start' }); }
    }) });
    return h('div', { class: 'demo' }, h('h3', {}, d.title), h('p', {}, d.description), run);
  }));
  const demoCard = h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Demo DAGs'), h('span', { class: 'sub' }, 'no device needed'),
    h('div', { class: 'right' }, h('label', { class: 'row', for: 'fast' }, fast, h('span', { class: 'hint' }, 'Fast mode (5× quicker)')))),
    h('div', { class: 'card-body stack' }, caps.test_capabilities_enabled ? null : callout('warn', 'The admin.test.* capabilities are disabled on this server. Set ', h('code', {}, 'admin.test_capabilities: true'), ' (or PAI_ADMIN_TEST_CAPABILITIES=1) and restart to enable demos.'),
      demos, demoOut));

  // ----------------------------------------------------------- 3. editor
  const area = h('textarea', { id: 'dag-json', spellcheck: 'false', 'aria-label': 'DAG JSON', autocapitalize: 'off', value: SAMPLE_DAG });
  const gutter = h('pre', { class: 'gutter', 'aria-hidden': 'true' });
  const status = h('div', { class: 'editor-status', role: 'status' });
  const serverIssues = h('div', {});
  const runDag = btn('Run DAG', { variant: 'primary', ic: 'play' });
  const insert = h('select', { class: 'select', 'aria-label': 'Insert a capability node', onchange: () => {
    if (!insert.value) return;
    try {
      const doc = JSON.parse(area.value); const list = Array.isArray(doc) ? doc : doc.tasks;
      list.push({ id: `node_${list.length + 1}`, capability: insert.value, parameters: {}, depends_on: [] });
      area.value = JSON.stringify(doc, null, 2); recheck();
    } catch { toast('Fix the JSON first, then insert a node.', 'error'); }
    insert.value = '';
  } }, h('option', { value: '' }, 'Insert node…'), caps.capabilities.map((c) => h('option', { value: c.id }, c.id)));
  let lastBadLine = 0;
  function recheck() {
    const v = validateDag(area.value, known);
    lastBadLine = v.parseError ? v.parseError.line : 0;
    const lines = area.value.split('\n').length;
    clear(gutter);
    for (let i = 1; i <= lines; i++) gutter.append(h('span', { class: i === lastBadLine ? 'bad' : '' }, i === lastBadLine ? `${i} ●` : String(i)), '\n');
    status.className = `editor-status ${v.ok ? 'ok' : 'bad'}`; clear(status);
    if (v.ok) status.append(icon('check'), `Valid — ${v.tasks.length} task${v.tasks.length === 1 ? '' : 's'}`);
    else if (v.parseError) status.append(icon('alert'), `JSON error at line ${v.parseError.line}, column ${v.parseError.col}: ${v.parseError.message}`);
    else status.append(icon('alert'), `${v.issues.length} problem${v.issues.length === 1 ? '' : 's'}: ${v.issues[0]}${v.issues.length > 1 ? ` (+${v.issues.length - 1} more)` : ''}`);
    runDag.disabled = !v.ok; return v;
  }
  area.addEventListener('input', () => { recheck(); clear(serverIssues); });
  area.addEventListener('scroll', () => { gutter.scrollTop = area.scrollTop; });
  area.addEventListener('keydown', (e) => { if (e.key === 'Tab' && !e.shiftKey) { e.preventDefault(); const p = area.selectionStart; area.setRangeText('  ', p, area.selectionEnd, 'end'); recheck(); } });
  runDag.addEventListener('click', () => busy(runDag, async () => {
    const v = recheck(); if (!v.ok) return;
    const doc = JSON.parse(area.value);
    clear(serverIssues);
    try { const r = await post('/admin/run/dag', { tasks: v.tasks, label: (!Array.isArray(doc) && doc.label) || 'custom dag' }); serverIssues.append(callout('info', `Started ${r.task_count} tasks. `, openRun(r.request_id))); toast('DAG started', 'success'); }
    catch (e) { serverIssues.append(callout('danger', h('b', {}, 'The server rejected this DAG'), h('ul', {}, (e.issues?.length ? e.issues : [e.message]).map((i) => h('li', {}, i))))); }
  }));
  const editorCard = h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Custom DAG'), h('span', { class: 'sub' }, 'compose nodes and dependencies'), h('div', { class: 'right' }, insert)),
    h('div', { class: 'card-body stack' }, h('div', { class: 'editor' }, gutter, area), status, serverIssues,
      h('div', { class: 'row' }, runDag, btn('Reset', { ic: 'refresh', onclick: () => { area.value = SAMPLE_DAG; recheck(); clear(serverIssues); } }),
        h('span', { class: 'hint' }, 'Each node: id, capability, parameters, depends_on, type (one_shot | long_running | stream).'))));

  // --------------------------------------------------------- 4. tools
  page.append(pageHead('Playground', 'Run things on purpose: goals, demo DAGs, your own DAGs.'),
    ...(isQuiet() ? [h('div', { class: 'pg-layout' }, h('div', { class: 'stack' }, goalCard, demoCard), editorCard)]   // quiet: the editor beside the rest (board AdminPlayground)
      : [goalCard, demoCard, editorCard]));
  recheck();
  return { unmount() { alive = false; } };
}
