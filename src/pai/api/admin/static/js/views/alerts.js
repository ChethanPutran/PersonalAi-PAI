// Alerts (PAI-OBS-010, board AdminAlerts): the fixed rules the server checks every minute (device offline, provider
// failing, requests failing, user near limit, database, device resources, cloud server hours) and the recent alerts.
// A rule's switch turns it on/off; clicking the rule changes its threshold, severity and whether admins get a bell entry.
// Alerts are acknowledged or resolved here; ones whose cause went away resolve by themselves.
import { h, debounce, patchInto } from '../dom.js';
import { api } from '../api.js';
import { btn, formDialog, errorState, emptyState, pageHead, toast, busy } from '../ui.js';
import { isQuiet } from '../look.js';
import { fmtDayTime } from '../quiet_views_model.js';
import {
  alertTone, stateLabel, resolvedHow, deliveryLabel, thresholdText, parseThreshold, recentAlerts, openCount, isOpen,
} from '../alerts_model.js';

const SEVERITIES = [
  { value: 'info', label: 'Info' }, { value: 'warning', label: 'Warning' }, { value: 'critical', label: 'Critical' },
];
const UNIT_HINT = { minutes: 'Minutes', percent: 'Percent (0 to 100)', ms: 'Milliseconds' };

export async function mount(container, ctx) {
  const quiet = isQuiet();
  let alive = true;
  let state = { loading: true, error: null, off: false, rules: null, alerts: [], filter: 'all' };

  const checkBtn = btn('Check now', { variant: quiet ? 'primary' : '', ic: quiet ? '' : 'refresh', onclick: () => checkNow() });
  const topActions = quiet ? h('div', { class: 'topbar-actions', id: 'alerts-actions' }, checkBtn) : null;
  if (topActions) document.querySelector('.topbar .q-live')?.before(topActions);

  const rulesCard = h('section', { class: 'card fit-card alerts-rules', 'aria-label': 'Rules' });
  const recentCard = h('section', { class: 'card fit-card alerts-recent', 'aria-label': 'Recent alerts' });
  const seg = h('div', { class: quiet ? 'seg q-seg' : 'seg', role: 'group', 'aria-label': 'Show' },
    ['open', 'all'].map((v) => h('button', { type: 'button', 'data-v': v, onclick: () => { state.filter = v; loadAlerts(); } }, v === 'open' ? 'Open' : 'All')));
  const page = h('div', { class: 'page fit alerts-page' },
    pageHead('Alerts', 'Choose what PAI tells you about, and where.', ...(topActions && topActions.isConnected ? [] : [checkBtn])),
    h('div', { class: 'alerts-grid' }, rulesCard, recentCard));
  container.append(page);

  async function loadRules() {
    try { state.rules = await api('GET', '/admin/alerts/rules'); state.error = null; state.off = false; }
    catch (e) { if (e.status === 404) state.off = true; else state.error = e; }
  }
  async function loadAlerts() {
    try {
      const params = { limit: 100, open: state.filter === 'open' ? 'true' : null };
      state.alerts = (await api('GET', '/admin/alerts', { params })).items || [];
    } catch (e) { if (e.status === 404) state.off = true; else state.error = e; }
    if (alive) render();
  }
  async function load() {
    await Promise.all([loadRules(), loadAlerts()]);
    state.loading = false;
    if (alive) render();
  }

  async function checkNow() {
    await busy(checkBtn, async () => {
      try {
        const r = await api('POST', '/admin/alerts/check');
        toast(r.fired.length ? `${r.fired.length} new alert${r.fired.length === 1 ? '' : 's'}` : 'Checked: nothing new', 'success');
        await load();
      } catch (e) { toast(e.message, 'error', { title: 'Check failed' }); }
    });
  }

  async function saveRule(rule, change) {
    await api('PUT', `/admin/alerts/rules/${rule.rule}`, { body: change });
    await load();
  }

  function editRule(rule) {
    const fields = [];
    if (rule.unit !== 'none') {
      fields.push({ name: 'threshold', label: 'Threshold', value: String(rule.threshold), hint: UNIT_HINT[rule.unit] || '' });
    }
    fields.push({ name: 'severity', label: 'Severity', type: 'select', value: rule.severity, options: SEVERITIES });
    fields.push({ name: 'notify', label: 'Also put it in every admin\'s notifications (the bell)', type: 'checkbox', value: rule.notify });
    formDialog({ title: rule.name, submitLabel: 'Save', fields,
      onSubmit: async (v) => {
        const change = { severity: v.severity, notify: v.notify };
        if (rule.unit !== 'none') {
          const t = parseThreshold(v.threshold, rule.unit);
          if (t.error) throw new Error(t.error);
          change.threshold = t.value;
        }
        await saveRule(rule, change);
        toast('Rule saved', 'success');
      } });
  }

  function ruleRow(rule) {
    const input = h('input', { type: 'checkbox', checked: rule.enabled, 'aria-label': `${rule.name}: on or off`,
      onclick: (e) => e.stopPropagation(),
      onchange: async (e) => {
        const on = e.target.checked;
        e.target.disabled = true;
        try { await saveRule(rule, { enabled: on }); toast(on ? `${rule.name} on` : `${rule.name} off`, 'success'); }
        catch (err) { e.target.checked = !on; toast(err.message, 'error', { title: 'Not saved' }); }
        finally { e.target.disabled = false; }
      } });
    const sw = h('label', { class: 'switch', onclick: (e) => e.stopPropagation() }, input, h('span', { class: 'knob' }),
      quiet ? null : h('span', { class: 'switch-label' }, rule.enabled ? 'on' : 'off'));
    const extra = [
      rule.unit !== 'none' && !rule.description.includes(thresholdText(rule.threshold, rule.unit)) ? thresholdText(rule.threshold, rule.unit) : null,
      rule.open ? `${rule.open} open` : null,
      rule.skipped ? 'could not be checked' : null,
    ].filter(Boolean);
    return h('div', { class: `alert-rule${rule.enabled ? '' : ' off'}`, role: 'button', tabindex: '0', 'data-rule': rule.rule,
      title: 'Change threshold, severity and notifications',
      onclick: () => editRule(rule), onkeydown: (e) => { if (e.key === 'Enter') editRule(rule); } },
    h('div', { class: 'alert-rule-text' },
      h('strong', {}, rule.name),
      h('span', { class: 'sub-line' }, rule.description, extra.length ? ` · ${extra.join(' · ')}` : '')),
    h('span', { class: 'alert-delivery' }, deliveryLabel(rule)),
    sw);
  }

  function alertRow(a) {
    const how = resolvedHow(a);
    const actions = isOpen(a) ? h('div', { class: 'row-actions' },
      a.state === 'firing' ? btn('Acknowledge', { size: 'sm', onclick: (e) => act(e, a, 'acknowledge') }) : null,
      btn('Resolve', { size: 'sm', onclick: (e) => act(e, a, 'resolve') })) : null;
    return h('div', { class: `alert-item ${a.state}`, 'data-alert': a.id },
      h('span', { class: `alert-dot tone-${alertTone(a)}`, 'aria-hidden': 'true' }),
      h('div', { class: 'alert-text' },
        h('span', { class: 'alert-title' }, a.title),
        h('span', { class: 'sub-line' }, [stateLabel(a.state), how || null, a.detail || null].filter(Boolean).join(' · '))),
      actions,
      h('time', { class: 'alert-time', datetime: a.last_seen_at }, fmtDayTime(a.last_seen_at)));
  }

  async function act(e, a, what) {
    e.stopPropagation();
    await busy(e.currentTarget, async () => {
      try { await api('POST', `/admin/alerts/${a.id}/${what}`); await loadAlerts(); await loadRules(); render(); }
      catch (err) { toast(err.message, 'error', { title: what === 'resolve' ? 'Not resolved' : 'Not acknowledged' }); }
    });
  }

  function render() {
    for (const b of seg.children) b.setAttribute('aria-pressed', String(b.dataset.v === state.filter));
    if (state.off) {
      patchInto(rulesCard, (el) => el.replaceChildren(emptyState('Alerts are off', 'Turn on alerts.enabled in Settings to have PAI check its rules.', 'alert')));
      recentCard.hidden = true;
      return;
    }
    recentCard.hidden = false;
    patchInto(rulesCard, (el) => {
      const head = h('div', { class: 'card-head' }, h('h2', {}, 'Rules'));
      if (state.loading && !state.rules) { el.replaceChildren(head, h('div', { class: 'empty-inline' }, 'Loading…')); return; }
      if (state.error && !state.rules) { el.replaceChildren(head, errorState(state.error, load)); return; }
      el.replaceChildren(head, h('div', { class: 'alert-rules fit-scroll' }, (state.rules?.rules || []).map(ruleRow)));
    });
    patchInto(recentCard, (el) => {
      const n = openCount(state.alerts);
      const head = h('div', { class: 'card-head' }, h('h2', {}, 'Recent'),
        n ? h('span', { class: 'sub' }, `${n} open`) : null, h('div', { class: 'right' }, seg));
      const items = recentAlerts(state.alerts, state.filter);
      if (state.loading && !state.alerts.length) { el.replaceChildren(head, h('div', { class: 'empty-inline' }, 'Loading…')); return; }
      if (!items.length) {
        el.replaceChildren(head, h('div', { class: 'empty-inline alerts-empty' },
          state.filter === 'open' ? 'Nothing needs you right now.' : 'No alerts yet.'));
        return;
      }
      el.replaceChildren(head, h('div', { class: 'alert-list fit-scroll' }, items.map(alertRow)));
    });
  }

  const reload = debounce(() => { loadRules().then(loadAlerts); }, 300);
  const onEvent = (e) => { if (String(e.detail?.event || '').startsWith('alert.')) reload(); };
  ctx.bus.addEventListener('event', onEvent);
  ctx.bus.addEventListener('reconnected', reload);
  render();
  load();
  return { unmount() { alive = false; topActions?.remove(); ctx.bus.removeEventListener('event', onEvent); ctx.bus.removeEventListener('reconnected', reload); } };
}
