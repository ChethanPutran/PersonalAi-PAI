// Backups (PAI-API-008, board AdminBackups): the last backup with "Back up now", the schedule, how to restore, and the
// list of backups with Download and Delete. Restore is NOT a button on purpose: it replaces every account and setting,
// so it is done on the server with pai-restore-backup while the backend is stopped.
import { h, patchInto } from '../dom.js';
import { api, get } from '../api.js';
import { btn, busy, confirmDialog, copyTextButton, errorState, pageHead, statusChip, toast } from '../ui.js';
import { every } from '../poll.js';
import { isQuiet } from '../look.js';
import { fmtDayTime } from '../quiet_views_model.js';
import { fmtBytes, includesText, keepOptions, lastFinished, scheduleChange, scheduleOptions, scheduleText, statusPill } from '../backups_model.js';

function pill(status) {
  const p = statusPill(status);
  return statusChip(p.cls, p.text);
}

function select(id, options, value, onchange) {
  return h('select', { id, class: 'select', onchange: (e) => onchange(e.target.value) },
    options.map((o) => h('option', { value: String(o.value), selected: String(o.value) === String(value) }, o.label)));
}

export async function mount(container) {
  const top = h('div', { class: 'bk-top' });
  const list = h('div', { class: 'card' });
  container.append(h('div', { class: 'page bk-page' },
    pageHead('Backups', 'Back up your server: users, devices, chats, settings, memory, notes and documents. Restore runs on the server, with the backend stopped.',
      btn('Refresh', { ic: 'refresh', onclick: () => load() })), top, list));
  let alive = true; let data = null;

  async function backUpNow(button) {
    await busy(button, async () => {
      try {
        const rec = await api('POST', '/admin/backups');
        toast(rec.status === 'succeeded' ? `Backed up (${fmtBytes(rec.size)})` : `Backup failed: ${rec.error || 'unknown error'}`, rec.status === 'succeeded' ? 'success' : 'error');
      } catch (e) { toast(e.message, 'error'); }
    });
    await load();
  }

  async function saveSchedule(change) {
    try { data = await api('PUT', '/admin/backups/schedule', { body: change }); render(); toast('Schedule saved', 'success'); } catch (e) { toast(e.message, 'error'); await load(); }
  }

  async function download(b) {
    try {
      const res = await api('GET', `/admin/backups/${encodeURIComponent(b.id)}/download`, { raw: true });
      const blob = await res.blob(); const a = h('a', { href: URL.createObjectURL(blob), download: b.file || `pai-backup-${b.id}.tar.gz` });
      document.body.append(a); a.click(); a.remove();
    } catch (e) { toast(e.message, 'error'); }
  }

  async function remove(b) {
    const ok = await confirmDialog({ title: 'Delete this backup?', message: `The archive from ${fmtDayTime(b.started_at)} is deleted from the server. This cannot be undone.`, confirmLabel: 'Delete', danger: true, ic: 'trash' });
    if (!ok) return;
    try { await api('DELETE', `/admin/backups/${encodeURIComponent(b.id)}`); await load(); } catch (e) { toast(e.message, 'error'); }
  }

  function lastCard() {
    const last = lastFinished(data.backups);
    const now = btn(data.running ? 'Backing up…' : 'Back up now', { variant: 'primary', disabled: data.running, onclick: (e) => backUpNow(e.currentTarget) });
    return h('section', { class: 'card bk-card', 'aria-label': 'Last backup' },
      h('div', { class: 'bk-head' }, h('h3', {}, 'Last backup'), last ? pill(last.status) : null),
      h('div', { class: 'bk-big' }, last ? fmtDayTime(last.started_at) : 'Never'),
      last?.status === 'failed' && last.error ? h('p', { class: 'bk-note bad' }, last.error) : null,
      now);
  }

  function scheduleCard() {
    const value = data.enabled ? data.schedule : 'off';
    return h('section', { class: 'card bk-card', 'aria-label': 'Schedule' },
      h('div', { class: 'bk-head' }, h('h3', {}, 'Schedule')),
      h('label', { class: 'bk-field' }, h('span', {}, 'Back up'), select('bk-sched', scheduleOptions(data), value, (v) => saveSchedule(scheduleChange(v)))),
      h('label', { class: 'bk-field' }, h('span', {}, 'Keep'), select('bk-keep', keepOptions(data.keep_last), data.keep_last, (v) => saveSchedule({ keep_last: Number(v) }))),
      h('label', { class: 'bk-check' }, h('input', { type: 'checkbox', checked: data.include_files, onchange: (e) => saveSchedule({ include_files: e.target.checked }) }), h('span', {}, 'Include documents and note files')),
      h('p', { class: 'bk-note' }, data.next_run ? `Next: ${fmtDayTime(data.next_run)} (${scheduleText(data)})` : 'Only when you click Back up now.'));
  }

  function restoreCard() {
    return h('section', { class: 'card bk-card', 'aria-label': 'Restore' },
      h('div', { class: 'bk-head' }, h('h3', {}, 'Restore')),
      h('p', { class: 'bk-note' }, 'Restoring replaces every account, device and setting, so it is not a button here. On the server, stop the backend and run:'),
      h('code', { class: 'bk-cmd' }, data.restore_command),
      h('div', {}, copyTextButton(() => data.restore_command, 'Copy command')),
      h('p', { class: 'bk-note' }, `Backups are kept in ${data.directory}.`));
  }

  function table() {
    if (!data.backups.length) return h('div', { class: 'empty-inline' }, 'No backups yet. Click Back up now to make the first one.');
    return h('div', { class: 'table-wrap' }, h('table', { class: 'data', id: 'backups-table' },
      h('thead', {}, h('tr', {}, ['When', 'Includes', 'Size', 'Status', ''].map((c) => h('th', { scope: 'col', class: c === 'Size' ? 'num' : '' }, c)))),
      h('tbody', {}, data.backups.map((b) => h('tr', {},
        h('td', {}, h('strong', {}, fmtDayTime(b.started_at)), h('span', { class: 'sub-line' }, b.trigger === 'schedule' ? 'Scheduled' : 'By hand')),
        h('td', {}, includesText(b.parts), b.error ? h('span', { class: 'sub-line bad' }, b.error) : null),
        h('td', { class: 'num' }, b.status === 'succeeded' ? fmtBytes(b.size) : '—'),
        h('td', {}, pill(b.status)),
        h('td', { class: 'right' }, h('div', { class: 'row-actions' },
          b.status === 'succeeded' ? btn('Download', { size: 'sm', ic: 'copy', onclick: () => download(b) }) : null,
          b.status !== 'running' ? btn('', { size: 'sm', ic: 'trash', title: 'Delete this backup', onclick: () => remove(b) }) : null)))))));
  }

  function render() {
    patchInto(top, (t) => {
      if (!data) return;
      t.append(isQuiet() ? h('div', { class: 'bk-grid' }, lastCard(), scheduleCard(), restoreCard()) : h('div', { class: 'stack' }, lastCard(), scheduleCard(), restoreCard()));
    });
    patchInto(list, (l) => { if (data) l.append(table()); });
  }

  async function load() {
    let error = null;
    try { data = await get('/admin/backups'); } catch (e) { error = e; }
    if (!alive) return;
    if (error) { patchInto(top, (t) => t.append(errorState(error, load))); patchInto(list, () => {}); return; }
    render();
  }

  await load();
  const timer = every(() => (data?.running ? load() : null), 3000);
  return { unmount() { alive = false; timer.stop(); } };
}
