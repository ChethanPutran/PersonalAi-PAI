// Skills (PAI-ORCH-023 5.6): how the skills that come with PAI are used and how often they fail. Read only. Of the skills
// people wrote themselves only totals are shown: their names and steps are private.
import { h, patchInto } from '../dom.js';
import { get } from '../api.js';
import { btn, errorState, pageHead, statusChip } from '../ui.js';
import { failureText, mostlyFails, ownText } from '../skills_model.js';

const COLUMNS = ['Skill', 'Runs', 'Users', 'Failures', 'Off', 'Copies'];

export async function mount(container) {
  const body = h('div', { class: 'stack' });
  container.append(h('div', { class: 'page' },
    pageHead('Skills', 'How the skills that come with PAI are used. Skills people write themselves are private: only totals are shown.',
      btn('Refresh', { ic: 'refresh', onclick: () => load() })), body));
  let alive = true;

  const row = (s) => h('tr', {},
    h('td', {}, h('strong', {}, s.name), h('span', { class: 'sub-line' }, s.description)),
    h('td', { class: 'num' }, s.kind === 'guide' ? '—' : String(s.runs)),
    h('td', { class: 'num' }, s.kind === 'guide' ? '—' : String(s.users)),
    h('td', {}, failureText(s), mostlyFails(s) ? statusChip('failed', 'Mostly fails') : null),
    h('td', { class: 'num' }, String(s.switched_off)),
    h('td', { class: 'num' }, String(s.copies)));

  async function load() {
    let data; let error = null;
    try { data = await get('/admin/skills'); } catch (e) { error = e; }
    if (!alive) return;
    patchInto(body, (b) => {
      if (error) { b.append(errorState(error, load)); return; }
      if (!data.enabled) b.append(h('div', { class: 'callout' }, 'Skills are switched off on this server. Turn them on in Settings, skills.'));
      b.append(
        h('div', { class: 'card' }, h('div', { class: 'table-wrap' }, h('table', { class: 'data ov-table', id: 'skills-table' },
          h('thead', {}, h('tr', {}, COLUMNS.map((c) => h('th', { scope: 'col' }, c)))),
          h('tbody', {}, data.builtin.map(row))))),
        h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Written by users')), h('div', { class: 'card-body', id: 'skills-own' }, ownText(data))),
        h('p', { class: 'muted' }, `Runs of the last ${data.days} days. Off: accounts that switched the skill off. Copies: accounts that changed it for themselves.`));
    });
  }

  await load();
  return { unmount() { alive = false; } };
}
