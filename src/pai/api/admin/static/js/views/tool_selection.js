// "How the tools were chosen": one line per step (RAG, keywords, model) that opens to the tools it kept and left out.
import { h } from '../dom.js';
import { fmtMs } from '../format.js';

const families = (groups) => h('div', { class: 'ov-families' }, groups.map((g) => h('div', {}, h('b', {}, g.family), ' ',
  h('span', { class: 'mono faint' }, g.ids.map((id) => id.slice(g.family.length + 1)).join(', ')))));

function stepRow(s, i, open) {
  const time = s.ms == null ? '' : ` · ${fmtMs(s.ms)}`;
  const title = h('span', { class: 'ov-value-title' }, `${i + 1}. ${s.label}`);
  if (!s.filtered) return h('div', { class: 'ov-select-step' }, title, h('span', { class: 'hl-warn' }, ` · filtered nothing: ${s.why}`), h('span', { class: 'faint' }, ` · ${s.offered} tools${time}`));
  return h('details', { class: 'ov-value ov-select-step', open }, h('summary', {}, title, h('span', { class: 'faint' }, ` · kept ${s.keptCount} of ${s.offered} tools${time}`)),
    h('div', { class: 'faint' }, `Kept (${s.keptCount})`, s.always.length ? `; for every request: ${s.always.join(', ')}` : ''), families(s.kept),
    h('div', { class: 'faint' }, `Left out (${s.leftOutCount})`), s.leftOut.length ? families(s.leftOut) : h('div', { class: 'faint' }, 'nothing'));
}

/** `steps` from selectionSteps(); null when there are none. */
export function selectionBlock(steps, { open = false } = {}) {
  if (!steps?.length) return null;
  return h('div', { class: 'ov-select' }, h('b', {}, 'How the tools were chosen'), steps.map((s, i) => stepRow(s, i, open)));
}
