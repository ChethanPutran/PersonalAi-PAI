// Registrations (PAI-SEC-016): how people join this server, accounts waiting for approval, and invite codes.
// Approve = POST /admin/registrations/{id}/approve; reject = delete the account (DELETE /system/users/{id}).
import { h, patchInto } from '../dom.js';
import { api } from '../api.js';
import { btn, callout, confirmDialog, copyToClipboard, errorState, formDialog, modal, pageHead, statusChip } from '../ui.js';
import { fmtDateTime } from '../format.js';
import { inviteChip, inviteCodeMessage, inviteFor, inviteRequest, modeInfo } from '../registrations_model.js';

export async function mount(container, ctx) {
  const body = h('div', { class: 'stack' });
  const create = btn('Create invite', { variant: 'primary', ic: 'plus', onclick: () => openInvite() });
  create.id = 'btn-create-invite';
  container.append(h('div', { class: 'page' },
    pageHead('Registrations', 'Who may join this server, accounts waiting for your approval, and invite codes.',
      create, btn('Refresh', { ic: 'refresh', onclick: () => load() })), body));
  let alive = true;
  let data = null;

  const changed = (message) => { ctx.toast(message, 'success'); load(); ctx.adminData.refresh(); };

  async function approve(p) {
    try { await api('POST', `/admin/registrations/${p.id}/approve`); changed(`${p.email} can sign in now`); }
    catch (e) { ctx.toast(e.message, 'error'); }
  }
  async function reject(p) {
    if (!(await confirmDialog({ title: `Reject ${p.email}?`, message: 'The account is deleted. The person can register again later, and you will be asked again.',
      confirmLabel: 'Reject', danger: true, ic: 'trash' }))) return;
    try { await api('DELETE', `/system/users/${p.id}`); changed(`${p.email} rejected`); }
    catch (e) { ctx.toast(e.message, 'error'); }
  }
  async function revoke(invite) {
    if (!(await confirmDialog({ title: 'Withdraw this invite?', message: `The code for ${inviteFor(invite)} stops working at once.`,
      confirmLabel: 'Withdraw', danger: true, ic: 'trash' }))) return;
    try { await api('DELETE', `/admin/registrations/invites/${invite.id}`); changed('Invite withdrawn'); }
    catch (e) { ctx.toast(e.message, 'error'); }
  }
  function openInvite() {
    const days = data ? data.invite_code_days : 7;
    formDialog({ title: 'Create invite', submitLabel: 'Create code', fields: [
      { name: 'email', label: 'For (optional)', type: 'email', placeholder: 'name@example.com', hint: 'Only this address can use the code. Leave empty for anyone you give it to.' },
      { name: 'note', label: 'Note (optional)', placeholder: 'Who it is for', hint: 'Shown only to admins, up to 80 characters.' },
      { name: 'days', label: 'Works for (days)', type: 'number', placeholder: String(days), hint: `Default ${days} days, at most 90.` }],
    onSubmit: async (values) => {
      const { body: request, error } = inviteRequest(values);
      if (error) throw new Error(error);
      const issued = await api('POST', '/admin/registrations/invites', { body: request });
      showCode(issued);
      changed('Invite created');
    } });
  }
  function showCode(issued) {
    const copy = btn('Copy', { ic: 'copy', onclick: async () => {
      const ok = await copyToClipboard(issued.code); copy.querySelector('span').textContent = ok ? 'Copied' : 'Copy failed';
    } });
    copy.id = 'btn-copy-invite-code';
    const m = modal({ title: 'Invite code', body: h('div', {},
      h('p', { class: 'reset-code', id: 'invite-code' }, h('code', {}, issued.code)),
      h('p', { class: 'muted' }, inviteCodeMessage(issued.invite))),
    actions: [copy, btn('Done', { variant: 'primary', onclick: () => m.close() })] });
  }

  const modeCard = (d) => {
    const info = modeInfo(d.mode);
    return h('div', { class: 'card', id: 'registration-mode' }, h('div', { class: 'card-head' }, h('h2', {}, 'How people join'), statusChip('admin', info.label)),
      h('div', { class: 'card-body stack' }, h('p', {}, info.text),
        h('p', { class: 'muted' }, 'Change it in Settings, security → authentication (', h('code', {}, info.how), '). An invite code works in every mode.')));
  };
  const pendingCard = (d) => h('div', { class: 'card' },
    h('div', { class: 'card-head' }, h('h2', {}, 'Waiting for approval'), h('span', { class: 'muted' }, `${d.pending.length} of at most ${d.max_pending}`)),
    d.pending.length
      ? h('div', { class: 'table-wrap' }, h('table', { class: 'data', id: 'pending-table' },
        h('thead', {}, h('tr', {}, ['Account', 'Registered', 'Decision'].map((c) => h('th', { scope: 'col' }, c)))),
        h('tbody', {}, d.pending.map((p) => h('tr', { 'data-user': p.id },
          h('td', {}, h('strong', {}, p.email), h('span', { class: 'sub-line' }, h('code', {}, p.id))),
          h('td', { title: p.created_at }, fmtDateTime(p.created_at)),
          h('td', {}, h('div', { class: 'row-actions' },
            btn('Approve', { size: 'sm', variant: 'primary', ic: 'check', onclick: () => approve(p) }),
            btn('Reject', { size: 'sm', variant: 'danger', ic: 'trash', onclick: () => reject(p) }))))))))
      : h('div', { class: 'empty-inline' }, d.mode === 'approval' ? 'Nobody is waiting.' : 'Nobody is waiting. New accounts wait here only in the Admin approval mode.'));
  const inviteRow = (invite) => {
    const [kind, label] = inviteChip(invite.state);
    return h('tr', { 'data-invite': invite.id },
      h('td', {}, h('strong', {}, inviteFor(invite)), invite.note ? h('span', { class: 'sub-line' }, invite.note) : null),
      h('td', {}, statusChip(kind, label)),
      h('td', { title: invite.created_at }, fmtDateTime(invite.created_at)),
      h('td', { title: invite.expires_at }, fmtDateTime(invite.expires_at)),
      h('td', {}, invite.used_at ? [invite.used_by_email || h('span', { class: 'faint' }, 'deleted account'), h('span', { class: 'sub-line' }, fmtDateTime(invite.used_at))] : '—'),
      h('td', {}, invite.state === 'active' ? btn('Withdraw', { size: 'sm', variant: 'danger-text', ic: 'trash', onclick: () => revoke(invite) }) : null));
  };
  const invitesCard = (d) => h('div', { class: 'card' },
    h('div', { class: 'card-head' }, h('h2', {}, 'Invites')),
    d.invites.length
      ? h('div', { class: 'table-wrap' }, h('table', { class: 'data', id: 'invites-table' },
        h('thead', {}, h('tr', {}, ['For', 'State', 'Created', 'Expires', 'Used by', ''].map((c) => h('th', { scope: 'col' }, c)))),
        h('tbody', {}, d.invites.map(inviteRow))))
      : h('div', { class: 'empty-inline' }, 'No invites yet. Create one to let someone join, whatever the mode.'));

  async function load() {
    let error = null; let next = null;
    try { next = await api('GET', '/admin/registrations'); } catch (e) { error = e; }
    if (!alive) return;
    if (next) data = next;
    patchInto(body, (b) => {
      if (error) { b.append(errorState(error, load)); return; }
      if (data.mode === 'open') b.append(callout('warn', 'Anyone who can reach this server can create an account and use it at once. Turn on admin approval or invite only in Settings to decide who joins.'));
      b.append(modeCard(data), pendingCard(data), invitesCard(data));
    });
  }

  await load();
  return { unmount() { alive = false; } };
}
