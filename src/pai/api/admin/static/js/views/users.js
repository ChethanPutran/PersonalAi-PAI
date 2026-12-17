// Users — list + create / edit / delete modals + per-user plugin toggles (same endpoints as the legacy page).
import { h, clear, morph, patchInto } from '../dom.js';
import { btn, statusChip, confirmDialog, formDialog, errorState, pageHead, modal } from '../ui.js';
import { api } from '../api.js';
import { fmtDateTime } from '../format.js';
import { resetCodeMessage } from '../password_reset_model.js';

export async function mount(container, ctx) {
  const body = h('div', { class: 'card' });
  const create = btn('Create user', { variant: 'primary', ic: 'plus', onclick: () => openCreate() });
  create.id = 'btn-create-user';
  container.append(h('div', { class: 'page' }, pageHead('Users', 'Accounts, admin access and which plugins each user has enabled.', create, btn('Refresh', { ic: 'refresh', onclick: () => ctx.adminData.refresh() })), body));
  let detail = null;                                         // the open plugins dialog: { id, el }
  const userById = (id) => (ctx.adminData.get().data?.users || []).find((x) => x.id === id);

  const done = (msg) => { ctx.toast(msg, 'success'); ctx.adminData.refresh(); };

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
  async function del(u) {
    if (!(await confirmDialog({ title: `Delete ${u.email || u.id}?`, message: 'This removes the account, its devices and its plugin choices, and signs it out everywhere. This cannot be undone.',
      confirmLabel: 'Delete user', danger: true, ic: 'trash', typeToConfirm: u.email || u.id }))) return;
    try { await api('DELETE', `/system/users/${u.id}`); done('User deleted'); } catch (e) { ctx.toast(e.message, 'error'); }
  }
  function pluginList(u) {                                   // handlers look the plugin up when clicked: the list is refreshed in place
    const items = u.plugins || [];
    if (!items.length) return h('div', { class: 'empty-inline' }, 'No plugins for this user.');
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
      body.append(h('div', { class: 'table-wrap' }, h('table', { class: 'data', id: 'users-table' },
        h('thead', {}, h('tr', {}, ['User', 'Created', 'Enabled', 'Total plugins', 'Details', 'Actions'].map((c) => h('th', { scope: 'col', class: c === 'Enabled' || c === 'Total plugins' ? 'num' : '' }, c)))),
        h('tbody', {}, users.map((u) => {
          return h('tr', {},
            h('td', {}, h('strong', {}, u.email || u.id), ' ', u.is_admin ? statusChip('admin') : null, h('span', { class: 'sub-line' }, h('code', {}, u.id))),
            h('td', { title: u.created_at || '' }, fmtDateTime(u.created_at)), h('td', { class: 'num' }, String(u.plugins_enabled ?? 0)), h('td', { class: 'num' }, String(u.plugins_total ?? 0)),
            h('td', {}, btn('', { size: 'sm', ic: 'info', title: 'Plugins of this user', onclick: () => showPlugins(u.id) })),
            h('td', {}, h('div', { class: 'row-actions' }, btn('', { size: 'sm', ic: 'edit', title: 'Edit user', onclick: () => openEdit(u) }),
              btn('', { size: 'sm', ic: 'lock', title: 'Reset password (one-time code)', onclick: () => resetCode(u) }),
              btn('', { size: 'sm', variant: 'danger', ic: 'trash', title: 'Delete user', onclick: () => del(u) }))));
        })))));
    });
  }
  const renderAll = (state) => {
    render(state);
    const u = detail && userById(detail.id);
    if (u) morph(detail.el, h('div', {}, pluginList(u)));
  };
  render(ctx.adminData.get());
  const off = ctx.adminData.subscribe(renderAll);
  return { unmount() { off(); } };
}
