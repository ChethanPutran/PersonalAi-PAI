// Code Review (dev tools only, PAI-OBS-008): start an overnight model review of a codebase, watch it, stop/resume it, read the findings.
// Every model-written string is put on the page with textContent (h() children), never as HTML.
import { isQuiet } from '../look.js';
import { h, clear } from '../dom.js';
import { api, get, post } from '../api.js';
import { every } from '../poll.js';
import { btn, busy, toast, callout, pageHead, statusChip, emptyState, confirmDialog, codeBlock, copyTextButton } from '../ui.js';
import { percent, etaText, isActive, stateChip, actionsFor, summaryLine, buildStartBody, groupFindings, findingText, VERDICT_LABEL } from '../code_review_model.js';

const SEV_CLASS = { high: 'failed', medium: 'warn', low: 'info' };

export async function mount(container) {
  let alive = true; let selected = null; let timer = null;
  const page = h('div', { class: 'page codereview-page' });
  container.append(page);

  let defaults;
  try { defaults = await get('/system/dev/code-review/defaults'); } catch (e) {
    page.append(pageHead('Code Review', ''), callout('warn', e.status === 404
      ? 'Code Review is only available on a development server with admin.dev_tools switched on.' : `Could not load: ${e.message}`));
    return { unmount() { alive = false; } };
  }
  if (!alive) return { unmount() {} };

  // ------------------------------------------------------------------ form
  const field = (id, label, el, hint) => h('div', { class: 'field' }, h('label', { for: id }, label), el, hint ? h('span', { class: 'hint' }, hint) : null);
  const inp = (id, ph, value = '') => h('input', { class: 'input', id, placeholder: ph, value, autocomplete: 'off', spellcheck: 'false' });
  const f = {
    root: inp('cr-root', defaults.root, ''), paths: inp('cr-paths', 'src/pai, device/src (blank = everything)'),
    include: inp('cr-include', '**/*.py'), exclude: inp('cr-exclude', 'extra globs, e.g. **/generated/**'),
    rules: h('textarea', { class: 'textarea', id: 'cr-rules', rows: 3, maxlength: 4000, placeholder: 'optional: the project\'s own rules, one per line (a violation is reported)' }),
    verify: h('select', { class: 'select', id: 'cr-verify' },
      h('option', { value: 'direct' }, 'direct: read the function and its uses, ask the model'),
      defaults.can_use_admin_ai ? h('option', { value: 'admin' }, 'admin AI: its tools read across files (PAI source only)') : null,
      h('option', { value: 'none' }, 'none: report unchecked findings')),
    workers: h('input', { class: 'input', id: 'cr-workers', type: 'number', min: 1, max: 8, value: '3' }),
    max_hours: h('input', { class: 'input', id: 'cr-hours', type: 'number', min: 0, max: 72, step: 0.5, placeholder: '0 = no limit' }),
    min_severity: h('select', { class: 'select', id: 'cr-sev' }, ['low', 'medium', 'high'].map((s) => h('option', { value: s }, `${s} and above`))),
  };
  const start = btn('Start review', { variant: 'primary', ic: 'play', onclick: () => busy(start, async () => {
    const body = buildStartBody(Object.fromEntries(Object.entries(f).map(([k, el]) => [k, el.value])));
    try { const r = await post('/system/dev/code-review/runs', body); toast(`Started: ${r.files} files`, 'success'); selected = r.id; await refresh(); }
    catch (e) { toast(e.message, 'error'); }
  }) });
  const form = h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'New review'),
    h('span', { class: 'sub' }, 'reads files under the root; never changes them')),
  h('div', { class: 'card-body stack' },
    field('cr-root', 'Root folder', f.root, `blank = ${defaults.root}. Allowed: ${defaults.allowed_roots.join(', ')}`),
    field('cr-paths', 'Folders or files (comma separated)', f.paths), h('div', { class: 'row' }, field('cr-include', 'Include', f.include), field('cr-exclude', 'Also exclude', f.exclude)),
    field('cr-rules', 'Project rules', f.rules), field('cr-verify', 'Second check of each finding', f.verify),
    h('div', { class: 'row' }, field('cr-workers', 'Parallel calls', f.workers), field('cr-hours', 'Stop after (hours)', f.max_hours), field('cr-sev', 'Report', f.min_severity)),
    h('div', { class: 'row' }, start, h('span', { class: 'hint' }, 'Runs as you (counts toward your LLM usage). Safe to close this page: it keeps running; Resume continues after a restart.'))));

  // ------------------------------------------------------------------ runs and detail
  const runsBox = h('div', { class: 'card' }); const detailBox = h('div', { class: 'stack' });
  page.append(pageHead('Code Review', 'An overnight, resumable review of a codebase with the model you have configured. Findings are checked before they are shown, and are leads, not proof.'),
    isQuiet() ? h('div', { class: 'cr-layout' }, h('div', { class: 'stack' }, form, runsBox), detailBox)   // quiet: findings beside the form and runs (board AdminCodeReview)
      : h('div', { class: 'stack' }, form, runsBox, detailBox));

  async function download(run, format) {
    try {
      const res = await api('GET', `/system/dev/code-review/runs/${run.id}/report`, { params: { format }, raw: true });
      const blob = await res.blob(); const a = h('a', { href: URL.createObjectURL(blob), download: `code-review-${run.id}.${format === 'json' ? 'json' : 'md'}` });
      document.body.append(a); a.click(); a.remove();
    } catch (e) { toast(e.message, 'error'); }
  }

  function runRow(run) {
    const p = run.progress || {}; const chip = stateChip(p.state); const a = actionsFor(run); const pct = percent(p);
    const fill = h('div', { class: 'cr-bar-fill' }); fill.style.width = `${pct}%`;   // CSSOM, not a style attribute: the admin CSP allows it
    const bar = h('div', { class: 'meter cr-bar', role: 'progressbar', 'aria-valuenow': String(pct), 'aria-valuemin': '0', 'aria-valuemax': '100' },
      fill);
    const eta = isActive(p) ? etaText(p.eta_s) : '';
    return h('div', { class: `list-row cr-run${selected === run.id ? ' selected' : ''}` },
      h('div', { class: 'cr-line spread' },
        h('div', { class: 'cr-line' }, h('button', { class: 'link', type: 'button', onclick: () => { selected = run.id; refresh(); } }, run.id),
          statusChip(chip.cls, chip.label), eta ? h('span', { class: 'hint' }, `about ${eta} left`) : null),
        h('div', { class: 'cr-line tight' },
          a.stop ? btn('Stop', { size: 'sm', onclick: () => post(`/system/dev/code-review/runs/${run.id}/stop`).then(refresh).catch((e) => toast(e.message, 'error')) }) : null,
          a.resume ? btn('Resume', { size: 'sm', variant: 'primary', onclick: () => post(`/system/dev/code-review/runs/${run.id}/resume`).then(refresh).catch((e) => toast(e.message, 'error')) }) : null,
          a.report ? btn('Report', { size: 'sm', onclick: () => download(run, 'md') }) : null,
          a.report ? btn('JSON', { size: 'sm', onclick: () => download(run, 'json') }) : null,
          a.remove ? btn('Delete', { size: 'sm', variant: 'danger', onclick: async () => { if (await confirmDialog({ title: 'Delete this run?', message: 'Its findings and reports are removed.', confirmLabel: 'Delete', danger: true })) { try { await api('DELETE', `/system/dev/code-review/runs/${run.id}`); if (selected === run.id) selected = null; refresh(); } catch (e) { toast(e.message, 'error'); } } } }) : null)),
      bar, h('div', { class: 'hint' }, [summaryLine(p), p.current && isActive(p) ? `now: ${p.current}` : '', p.error ? `note: ${p.error}` : ''].filter(Boolean).join('  ·  ')));
  }

  const filters = { verdict: 'yes', severity: '', path: '' };
  async function renderDetail() {
    if (!selected) {                                               // quiet: the findings column says what will appear there
      clear(detailBox);
      if (isQuiet()) detailBox.append(h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Findings')), h('div', { class: 'card-body' }, emptyState('No run selected', 'Start a review, or open a run\'s Report: its findings show up here.', 'code'))));
      return;
    }
    let list; try { list = (await get(`/system/dev/code-review/runs/${selected}/findings`, { params: { ...filters, limit: 300 } })).findings; } catch (e) { clear(detailBox); detailBox.append(callout('warn', e.message)); return; }
    if (!alive) return;
    const sel = (key, opts) => h('select', { class: 'select', 'aria-label': key, onchange: (e) => { filters[key] = e.target.value; renderDetail(); } },
      opts.map(([v, l]) => h('option', { value: v, selected: filters[key] === v }, l)));
    const path = h('input', { class: 'input', placeholder: 'path contains…', value: filters.path, 'aria-label': 'path filter', onchange: (e) => { filters.path = e.target.value.trim(); renderDetail(); } });
    const body = list.length ? groupFindings(list).map((g) => h('div', { class: 'stack' }, h('h3', {}, g.area), g.items.map(card)))
      : [emptyState('No findings here', filters.verdict === 'yes' ? 'Nothing confirmed yet. Try "any verdict".' : 'Nothing matches the filters.')];
    clear(detailBox);
    detailBox.append(h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, `Findings · ${selected}`), h('span', { class: 'sub' }, `${list.length} shown`)),
      h('div', { class: 'card-body stack' }, h('div', { class: 'row' },
        sel('verdict', [['yes', 'confirmed'], ['unsure', 'unsure'], ['pending', 'not checked'], ['no', 'rejected'], ['', 'any verdict']]),
        sel('severity', [['', 'any severity'], ['high', 'high'], ['medium', 'medium'], ['low', 'low']]), path), ...body)));
  }
  function card(x) {
    return h('div', { class: 'card cr-finding' },
      h('div', { class: 'cr-line spread' },
        h('div', { class: 'cr-line' }, statusChip(SEV_CLASS[x.severity] || 'info', x.severity), h('span', { class: 'hint' }, x.category),
          statusChip(x.verdict === 'yes' ? 'completed' : x.verdict === 'no' ? 'failed' : 'queued', VERDICT_LABEL[x.verdict] || x.verdict)),
        copyTextButton(() => findingText(x), 'Copy')),
      h('code', {}, `${x.path}:${x.line}`), h('div', {}, x.claim), x.why ? h('div', { class: 'hint' }, `Why: ${x.why}`) : null,
      x.quote ? codeBlock(x.quote, { max: 200 }) : null, x.suggestion ? h('div', { class: 'hint' }, `Fix: ${x.suggestion}`) : null,
      x.verdict_reason ? h('div', { class: 'hint' }, `Check: ${x.verdict_reason}`) : null, x.failing_input ? h('div', { class: 'hint' }, `Failing input: ${x.failing_input}`) : null);
  }

  async function refresh() {
    if (!alive) return;
    let runs; try { runs = (await get('/system/dev/code-review/runs')).runs; } catch (e) { return; }
    if (!alive) return;
    clear(runsBox);
    runsBox.append(h('div', { class: 'card-head' }, h('h2', {}, 'Runs'), h('span', { class: 'sub' }, `${runs.length}`)),
      runs.length ? h('div', {}, runs.map(runRow)) : h('div', { class: 'card-body' }, emptyState('No reviews yet', 'Start one above.')));
    if (!selected && runs[0]) selected = runs[0].id;
    await renderDetail();
    timer?.stop(); timer = every(refresh, runs.some((r) => r.running) ? 3000 : 15000);
  }
  await refresh();
  return { unmount() { alive = false; timer?.stop(); } };
}
