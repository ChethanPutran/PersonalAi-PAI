// Artifacts — files the server holds for tasks (artifact.create, staged photos). Metadata only; they expire by themselves.
import { h, patchInto } from '../dom.js';
import { btn, errorState, pageHead } from '../ui.js';
import { get } from '../api.js';
import { fmtBytes } from '../resources_model.js';
import { every } from '../poll.js';
import { icon } from '../icons.js';
import { isQuiet } from '../look.js';
import { fileTone, expiresSoon } from '../admin_quiet_model.js';

const left = (s) => (s >= 60 ? `${Math.floor(s / 60)} min ${s % 60 ? `${s % 60} s` : ''}`.trim() : `${s} s`);

function madeBy(o) {
  if (!o) return h('span', { class: 'sub-line' }, 'unknown');
  const link = o.request_id ? h('a', { href: `#traces`, title: `Open Traces and search for ${o.request_id}` }, h('code', {}, o.request_id.slice(0, 8))) : null;
  return h('div', {}, h('code', {}, o.capability || '?'), o.task_name ? ` — ${o.task_name}` : '',
    h('span', { class: 'sub-line' }, o.spec_id ? `task ${o.spec_id}` : '', o.task_id ? ` (${o.task_id.slice(0, 8)})` : '', o.request_id ? ' · request ' : '', link,
      o.from_device ? `from device ${o.from_device}` : ''));
}

export async function mount(container, ctx) {
  const body = h('div', { class: 'card' });
  container.append(h('div', { class: 'page' },
    pageHead('Artifacts', 'Files the server holds for tasks (made by artifact.create or staged from a device). Only details are shown, never the content. Each expires after about an hour.',
      btn('Refresh', { ic: 'refresh', onclick: () => load() })), body));
  let alive = true;

  async function load() {
    let data = null; let error = null;
    try { data = await get('/admin/artifacts'); } catch (e) { error = e; }
    if (!alive) return;
    patchInto(body, (b) => {
      if (!data) { b.append(errorState(error, load)); return; }
      if (!data.enabled) { b.append(h('div', { class: 'empty-inline' }, 'The artifact store is not available.')); return; }
      if (!data.artifacts.length) { b.append(h('div', { class: 'empty-inline' }, 'No files are held right now.')); return; }
      const quiet = isQuiet();
      b.append(quiet ? h('div', { class: 'ar-sum' }, h('strong', {}, `${data.count} file${data.count === 1 ? '' : 's'}, ${fmtBytes(data.total_bytes)} in all`), h('span', { class: 'faint' }, 'Refreshes every 10 s'))
        : h('div', { class: 'sub-line' }, `${data.count} file(s), ${fmtBytes(data.total_bytes)} in all`),
        h('div', { class: 'table-wrap' }, h('table', { class: 'data', id: 'artifacts-table' },
          h('thead', {}, h('tr', {}, ['Id', 'Name', 'Type', 'Size', 'Owner', 'Made by', 'Expires in', 'sha256'].map((c) => h('th', { scope: 'col', class: c === 'Size' ? 'num' : '' }, c)))),
          h('tbody', {}, data.artifacts.map((a) => h('tr', {},
            h('td', {}, h('code', {}, a.id)),
            h('td', {}, quiet ? h('div', { class: 'q-cell' }, h('span', { class: `q-mark xs tone-${fileTone(a.media_type)}`, 'aria-hidden': 'true' }, icon('copy')), h('strong', {}, a.name)) : a.name),
            h('td', {}, a.media_type),
            h('td', { class: 'num' }, fmtBytes(a.size_bytes)), h('td', {}, h('code', {}, a.user_id)),
            h('td', {}, madeBy(a.origin)), h('td', { class: quiet && expiresSoon(a.expires_in_seconds) ? 'ar-soon' : null }, left(a.expires_in_seconds)), h('td', {}, h('code', { title: a.sha256 }, `${a.sha256.slice(0, 12)}…`))))))));
    });
  }
  await load();
  const timer = every(load, 10000);
  return { unmount() { alive = false; timer.stop(); } };
}
