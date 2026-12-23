// Users — list + create / edit / delete modals + per-user plugin toggles (same endpoints as the legacy page).
import { h, clear, morph, patchInto } from '../dom.js';
import { btn, statusChip, confirmDialog, formDialog, errorState, pageHead, modal } from '../ui.js';
import { api } from '../api.js';
import { fmtDateTime, fmtCost } from '../format.js';
import { isQuiet } from '../look.js';
import { pluginCount, usageBar, serverLine, serverSize, parseLimit, avatarTone, userInitials } from '../admin_quiet_model.js';
import { resetCodeMessage } from '../password_reset_model.js';

export async function mount(container, ctx) {
  const quiet = isQuiet();
  const body = h('div', { class: 'card' });
  const create = btn('Create user', { variant: 'primary', ic: 'plus', onclick: () => openCreate() });
  create.id = 'btn-create-user';
  // Quiet look (board AdminUsers): AI use and cloud server columns, and the selected account's plugins, monthly limit
  // and cloud server below the table instead of a dialog.
  const below = quiet ? h('div', { class: 'us-detail', id: 'user-detail' }) : null;
  container.append(h('div', { class: 'page' }, pageHead('Users', quiet ? 'Accounts, admin access, which plugins each user has enabled, and their monthly limits.'
    : 'Accounts, admin access and which plugins each user has enabled.', create, btn('Refresh', { ic: 'refresh', onclick: () => { ctx.adminData.refresh(); loadExtras(); } })), body, below));
  let usage = {}; let servers = {}; let selected = null;     // quiet: GET /system/users/usage and /servers/admin/all, by user id
  async function loadExtras() {
    if (!quiet) return;
    const [u, sv] = await Promise.all([api('GET', '/system/users/usage').catch(() => null), api('GET', '/servers/admin/all').catch(() => null)]);
    usage = Object.fromEntries(((u && u.users) || []).map((x) => [x.id, x]));
    servers = Object.fromEntries(((sv && sv.servers) || []).map((x) => [x.user_id, x]));
    renderAll(ctx.adminData.get());
  }
  let detail = null;                                         // the open plugins dialog: { id, el }
  const userById = (id) => (ctx.adminData.get().data?.users || []).find((x) => x.id === id);

  const done = (msg) => { ctx.toast(msg, 'success'); ctx.adminData.refresh(); loadExtras(); };

  function openCreate() {
    formDialog({ title: 'Create user', submitLabel: 'Create', fields: [
      { name: 'email', label: 'Email', type: 'email', autocomplete: 'off' },
      { name: 'password', label: 'Password (min 8 chars)', type: 'password', autocomplete: 'new-password' },
      { name: 'is_admin', label: 'Grant admin access', type: 'checkbox' }],
    onSubmit: async (v) => { await api('POST', '/system/users', { body: { email: v.email.trim(), password: v.password, is_admin: v.is_admin } }); done('User created'); } });
  }
  function openEdit(u) {
    formDialog({ title: 'Edit user', submitLabel: 'Save', fields: [
      { name: 'email', label: 'Email', type: 'email', value: u.email || '' },
      { name: 'password', label: 'New password (leave blank to keep)', type: 'password', autocomplete: 'new-password' },
      { name: 'is_admin', label: 'Admin', type: 'checkbox', value: u.is_admin }],
    onSubmit: async (v) => {
      const patch = { email: v.email.trim(), is_admin: v.is_admin };
      if (v.password) patch.password = v.password;
      await api('PATCH', `/system/users/${u.id}`, { body: patch }); done('User updated');
    } });
  }
  async function copyText(text) {                            // the async API needs a secure context; the fallback covers plain http
    try { await navigator.clipboard.writeText(text); return true; } catch { /* fall through */ }
    const ta = h('textarea', { 'aria-hidden': 'true', tabindex: '-1' }); ta.value = text;
    document.body.append(ta); ta.select();
    let ok = false; try { ok = document.execCommand('copy'); } catch { ok = false; }
    ta.remove(); return ok;
  }
  async function resetCode(u) {                              // a one-time code the user enters on "Forgot password" (PAI-SEC-013)
    if (!(await confirmDialog({ title: 'Reset password?', message: `Make a one-time reset code for "${u.email || u.id}"? Any earlier code stops working.`, confirmLabel: 'Make code' }))) return;
    let res;
    try { res = await api('POST', `/system/users/${u.id}/password-reset-code`); } catch (e) { ctx.toast(e.message, 'error'); return; }
    const copy = btn('Copy', { ic: 'copy', onclick: async () => { const ok = await copyText(res.code); copy.querySelector('span').textContent = ok ? 'Copied' : 'Copy failed'; } });
    copy.id = 'btn-copy-reset-code';
    const m = modal({ title: 'Reset code', body: h('div', {},
      h('p', { class: 'reset-code', id: 'reset-code' }, h('code', {}, res.code)),
      h('p', { class: 'muted' }, resetCodeMessage(u.email, res.expires_at))),
    actions: [copy, btn('Done', { variant: 'primary', onclick: () => m.close() })] });
  }
  // Two-step verification (PAI-SEC-014): a chip when it is on, and a reset for an account that lost its authenticator.
  const twoStepChip = (u) => (u.two_factor ? h('span', { class: 'chip completed', title: 'Two-step verification is on' }, '2-step') : null);
  // Accounts waiting for approval (PAI-SEC-016): a chip, and Approve here as well as on the Registrations page.
  const pendingChip = (u) => (u.status === 'pending' ? statusChip('pending', 'Waiting for approval') : null);
  const approveBtn = (u) => (u.status === 'pending' ? btn('', { size: 'sm', variant: 'primary', ic: 'check', title: 'Approve this account', onclick: () => approve(u) }) : null);
  async function approve(u) {
    try { await api('POST', `/admin/registrations/${u.id}/approve`); done(`${u.email || u.id} can sign in now`); } catch (e) { ctx.toast(e.message, 'error'); }
  }
  const resetTwoStepBtn = (u) => (u.two_factor ? btn('', { size: 'sm', ic: 'shield', title: 'Reset two-step verification', onclick: () => resetTwoStep(u) }) : null);
  async function resetTwoStep(u) {
    if (!(await confirmDialog({ title: 'Reset two-step verification?', message: `Turn two-step verification off for "${u.email || u.id}"? They will be signed out everywhere and can sign in with the password alone, then set it up again. Do this only when they lost their authenticator app and their recovery codes.`,
      confirmLabel: 'Reset', danger: true, ic: 'shield' }))) return;
    try { await api('POST', `/system/users/${u.id}/two-factor/reset`); done('Two-step verification reset'); } catch (e) { ctx.toast(e.message, 'error'); }
  }
  async function del(u) {
    if (!(await confirmDialog({ title: `Delete ${u.email || u.id}?`, message: 'This removes the account, its devices and its plugin choices, and signs it out everywhere. This cannot be undone.',
      confirmLabel: 'Delete user', danger: true, ic: 'trash', typeToConfirm: u.email || u.id }))) return;
    try { await api('DELETE', `/system/users/${u.id}`); done('User deleted'); } catch (e) { ctx.toast(e.message, 'error'); }
  }
  function pluginList(u) {                                   // handlers look the plugin up when clicked: the list is refreshed in place
    const items = u.plugins || [];
    if (!items.length) return h('div', { class: 'empty-inline' }, 'No plugins for this user.');
    const flip = (p) => () => { const cur = userById(u.id)?.plugins?.find((x) => x.plugin_id === p.plugin_id); if (cur) toggle(userById(u.id), cur); };
    if (quiet) {
      return h('ul', { class: 'us-plist', id: 'user-plugins-table' }, items.map((p) => h('li', {}, h('code', {}, p.plugin_id),
        statusChip(p.is_enabled ? 'enabled' : 'disabled'), btn(p.is_enabled ? 'Disable' : 'Enable', { size: 'sm', onclick: flip(p) }))));
    }
    return h('div', { class: 'table-wrap' }, h('table', { class: 'data', id: 'user-plugins-table' },
      h('thead', {}, h('tr', {}, ['Plugin', 'Status', 'Action'].map((c) => h('th', { scope: 'col' }, c)))),
      h('tbody', {}, items.map((p) => h('tr', {}, h('td', {}, h('code', {}, p.plugin_id)), h('td', {}, p.is_enabled ? statusChip('enabled') : statusChip('disabled')),
        h('td', {}, btn(p.is_enabled ? 'Disable' : 'Enable', { size: 'sm', onclick: () => { const cur = userById(u.id)?.plugins?.find((x) => x.plugin_id === p.plugin_id); if (cur) toggle(userById(u.id), cur); } })))))));
  }
  function showPlugins(id) {
    const u = userById(id);
    if (!u) return;
    const el = h('div', {}, pluginList(u));
    detail = { id, el };
    const m = modal({ title: `Plugins of ${u.email || u.id}`, body: el, wide: true, onClose: () => { detail = null; }, actions: [btn('Close', { onclick: () => m.close() })] });
  }
  async function toggle(u, p) {
    try { await api('POST', `/system/users/${u.id}/plugins/${p.plugin_id}/toggle`, { body: { enabled: !p.is_enabled } }); done(`Plugin ${!p.is_enabled ? 'enabled' : 'disabled'}`); }
    catch (e) { ctx.toast(e.message, 'error'); }
  }

  function render({ data, error }) {
    patchInto(body, (body) => {
      if (!data) { body.append(error ? errorState(error, () => ctx.adminData.refresh()) : h('div', { class: 'empty-inline', role: 'status' }, 'Loading…')); return; }
      const users = data.users || [];
      if (!users.length) { body.append(h('div', { class: 'empty-inline' }, 'No users yet.')); return; }
      if (quiet) { body.append(quietTable(users)); return; }
      body.append(h('div', { class: 'table-wrap' }, h('table', { class: 'data', id: 'users-table' },
        h('thead', {}, h('tr', {}, ['User', 'Created', 'Enabled', 'Total plugins', 'Details', 'Actions'].map((c) => h('th', { scope: 'col', class: c === 'Enabled' || c === 'Total plugins' ? 'num' : '' }, c)))),
        h('tbody', {}, users.map((u) => {
          return h('tr', {},
            h('td', {}, h('strong', {}, u.email || u.id), ' ', u.is_admin ? statusChip('admin') : null, ' ', twoStepChip(u), ' ', pendingChip(u), h('span', { class: 'sub-line' }, h('code', {}, u.id))),
            h('td', { title: u.created_at || '' }, fmtDateTime(u.created_at)), h('td', { class: 'num' }, String(u.plugins_enabled ?? 0)), h('td', { class: 'num' }, String(u.plugins_total ?? 0)),
            h('td', {}, btn('', { size: 'sm', ic: 'info', title: 'Plugins of this user', onclick: () => showPlugins(u.id) })),
            h('td', {}, h('div', { class: 'row-actions' }, approveBtn(u), btn('', { size: 'sm', ic: 'edit', title: 'Edit user', onclick: () => openEdit(u) }),
              btn('', { size: 'sm', ic: 'lock', title: 'Reset password (one-time code)', onclick: () => resetCode(u) }),
              resetTwoStepBtn(u),
              btn('', { size: 'sm', variant: 'danger', ic: 'trash', title: 'Delete user', onclick: () => del(u) }))));
        })))));
    });
  }
  // ---------------------------------------------------------------- quiet look
  const avatar = (u) => h('span', { class: `us-avatar tone-${avatarTone(u.id)}`, 'aria-hidden': 'true' }, userInitials({ ...u, display_name: usage[u.id]?.display_name }));
  const bar = (pct, tone) => { const f = h('div', { class: `q-bar-fill ${tone}` }); f.style.width = `${Math.max(0, Math.min(100, pct || 0))}%`; return h('div', { class: 'q-bar-track' }, f); };
  function quietTable(users) {
    return h('div', { class: 'table-wrap' }, h('table', { class: 'data us-table', id: 'users-table' },
      h('thead', {}, h('tr', {}, [['User'], ['Created'], ['Plugins', 'num'], ['AI use this month'], ['Cloud server'], ['Actions', 'right']].map(([c, cls]) => h('th', { scope: 'col', class: cls || null }, c)))),
      h('tbody', {}, users.map((u) => {
        const ub = usageBar(usage[u.id], fmtCost); const sl = serverLine(servers[u.id]);
        return h('tr', { 'data-user': u.id, class: u.id === selected ? 'sel' : null, onclick: (e) => { if (!e.target.closest('button, a')) selectUser(u.id); } },
          h('td', {}, h('div', { class: 'q-cell' }, avatar(u), h('div', {}, h('strong', {}, u.email || u.id), ' ', u.is_admin ? statusChip('admin') : null, ' ', twoStepChip(u), ' ', pendingChip(u), h('span', { class: 'sub-line' }, h('code', { title: u.id }, u.id.length > 14 ? `${u.id.slice(0, 13)}…` : u.id))))),
          h('td', { title: u.created_at || '' }, u.created_at ? new Date(u.created_at).toLocaleDateString([], { day: 'numeric', month: 'short', year: 'numeric' }) : '—'),
          h('td', { class: 'num' }, pluginCount(u)),
          h('td', { class: 'us-use' }, ub ? [h('div', { class: 'us-use-line' }, h('span', {}, ub.used), h('span', { class: 'faint' }, ub.of)), bar(ub.pct, ub.tone)] : h('span', { class: 'faint' }, '—')),
          h('td', { class: 'us-srv' }, statusChip(sl.chipKind, sl.state), h('span', { class: 'sub-line' }, sl.hours)),
          h('td', { class: 'right' }, h('div', { class: 'row-actions' }, approveBtn(u), btn('', { size: 'sm', ic: 'edit', title: 'Edit user', onclick: () => openEdit(u) }),
            btn('', { size: 'sm', ic: 'lock', title: 'Reset password (one-time code)', onclick: () => resetCode(u) }),
            resetTwoStepBtn(u),
            btn('', { size: 'sm', variant: 'danger', ic: 'trash', title: 'Delete user', onclick: () => del(u) }))));
      }))));
  }
  function selectUser(id) {
    selected = id;
    body.querySelectorAll('tr[data-user]').forEach((tr) => tr.classList.toggle('sel', tr.dataset.user === id));
    renderDetail();
  }
  function limitCard(u) {
    const st = usage[u.id];
    if (!st) return h('div', { class: 'card us-card' }, h('h3', { class: 'card-title' }, 'Monthly AI limit'), h('div', { class: 'empty-inline' }, 'Usage tracking is not available.'));
    const ub = usageBar(st, fmtCost);
    const input = h('input', { class: 'input', id: 'user-limit-input', inputmode: 'decimal', 'aria-label': 'Limit for this account, USD per month',
      placeholder: st.limit_source === 'default' && st.limit_usd != null ? `Default (${fmtCost(st.limit_usd)})` : 'No limit', value: st.limit_source === 'account' ? String(st.limit_usd) : '' });
    const save = async (value) => {
      try { await api('PUT', `/system/users/${u.id}/usage-limit`, { body: { limit_usd: value } }); done(value == null ? 'Limit cleared' : 'Limit saved'); }
      catch (e) { ctx.toast(e.message, 'error'); }
    };
    return h('div', { class: 'card us-card' }, h('h3', { class: 'card-title' }, 'Monthly AI limit'),
      h('div', { class: 'us-big' }, h('strong', {}, ub.used), h('span', { class: 'faint' }, ` ${ub.of}`)), bar(ub.pct, ub.tone),
      h('p', { class: 'faint' }, st.limit_source === 'account' ? 'Set for this account.' : st.limit_usd != null ? 'From llm_cost.default_user_limit_usd. Set a limit to override it.' : 'No limit: llm_cost.default_user_limit_usd is not set.'),
      h('label', { class: 'us-label', for: 'user-limit-input' }, 'Limit for this account (USD per month)'),
      h('div', { class: 'row us-form' }, input,
        btn('Save', { variant: 'primary', onclick: () => { const v = parseLimit(input.value); if (v === undefined) { ctx.toast('Enter an amount in USD (0 or more), or leave it empty.', 'error'); return; } save(v); } }),
        btn('Clear', { onclick: () => save(null) })),
      h('p', { class: 'faint' }, 'Clear uses the default. Voice speech costs are not counted.'));
  }
  function serverCard(u) {
    const sv = servers[u.id];
    if (!sv) return h('div', { class: 'card us-card' }, h('h3', { class: 'card-title' }, 'Cloud server'), h('div', { class: 'empty-inline' }, 'This account has no cloud server.'));
    const sl = serverLine(sv); const lim = sv.usage?.limit_hours;
    const input = h('input', { class: 'input', id: 'user-hours-input', inputmode: 'decimal', 'aria-label': 'Monthly hours for this account', placeholder: lim != null ? `Default (${lim})` : 'No limit' });
    const act = async (fn, ok) => { try { await fn(); done(ok); } catch (e) { ctx.toast(e.message, 'error'); } };
    return h('div', { class: 'card us-card' }, h('div', { class: 'us-card-head' }, h('h3', { class: 'card-title' }, 'Cloud server'), statusChip(sl.chipKind, sl.state)),
      h('p', { class: 'faint' }, [serverSize(sv), sv.idle_timeout_minutes ? `stops after ${sv.idle_timeout_minutes} min idle` : null, sv.created_at ? `created ${fmtDateTime(sv.created_at)}` : null].filter(Boolean).join(' · ')),
      h('div', { class: 'us-use-line' }, h('span', {}, 'Hours this month'), h('span', { class: 'faint' }, sl.hours)), bar(sl.pct, sv.usage?.exceeded ? 'danger' : 'ok'),
      h('label', { class: 'us-label', for: 'user-hours-input' }, 'Monthly hours for this account'),
      h('div', { class: 'row us-form' }, input, btn('Save', { variant: 'primary', onclick: () => {
        const v = parseLimit(input.value);
        if (v === undefined || v === 0 || (v != null && v > 744)) { ctx.toast('Enter hours between 0 and 744, or leave it empty.', 'error'); return; }
        act(() => api('PUT', `/servers/admin/${sv.id}/hours-limit`, { body: { hours: v } }), 'Hours limit saved');
      } })),
      h('div', { class: 'row' }, sv.status === 'running' ? btn('Stop server', { size: 'sm', variant: 'danger-text', ic: 'stop', onclick: () => act(() => api('POST', `/servers/admin/${sv.id}/stop`), 'Server stopping') }) : null,
        btn('Delete server', { size: 'sm', variant: 'danger-text', ic: 'trash', onclick: async () => {
          if (await confirmDialog({ title: `Delete the cloud server of ${u.email || u.id}?`, message: 'The container and its volume are removed. This cannot be undone.', confirmLabel: 'Delete server', danger: true, ic: 'trash' }))
            act(() => api('DELETE', `/servers/admin/${sv.id}`), 'Server deleted');
        } })),
      h('p', { class: 'faint' }, 'A running server stops at the limit. Its volume is kept.'));
  }
  function renderDetail() {
    if (!below) return;
    const u = selected && userById(selected);
    if (!u) { clear(below); return; }
    const plugins = h('div', { class: 'card us-card us-plugins' }, h('div', { class: 'us-card-head' }, h('h3', { class: 'card-title' }, 'Plugins'), h('span', { class: 'faint' }, `${pluginCount(u)} enabled`)), pluginList(u));
    morph(below, h('div', { class: 'us-detail', id: 'user-detail' }, h('div', { class: 'us-detail-head' }, avatar(u), h('h2', {}, u.email || u.id)),
      h('div', { class: 'us-grid' }, plugins, limitCard(u), serverCard(u))));
  }

  const renderAll = (state) => {
    render(state);
    if (quiet) { const us = state.data?.users || []; if (!selected && us.length) selected = us[0].id; queueMicrotask(renderDetail); }
    const u = detail && userById(detail.id);
    if (u) morph(detail.el, h('div', {}, pluginList(u)));
  };
  renderAll(ctx.adminData.get());
  loadExtras();
  const off = ctx.adminData.subscribe(renderAll);
  return { unmount() { off(); } };
}
