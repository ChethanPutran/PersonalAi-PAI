// One graph node card, shared by the Graph tab and Live DAGs (PAI-API-010): a compact two-line card, the name (and the
// time it took) on the first line, what it ran on and its status on the second. Plus the arrowheads the edges end in.
import { s } from './dom.js';
import { truncate } from './format.js';
import { NODE_W, NODE_H } from './layout.js';

const INSET = 16;            // text starts after the status bar
const RIGHT = NODE_W - 12;   // right-aligned text ends here
const TITLE_CH = 7.6;        // rough width of one character of the title (semibold UI font), on the wide side
const SUB_CH = 6.8;          // and of the second line (monospace in the HUD look)

/** Characters of `text` that fit before a right-aligned `right` text on the same line. */
export function fitChars(right, perChar, minChars = 6) {
  const room = RIGHT - INSET - (right ? String(right).length * perChar + 14 : 0);
  return Math.max(minChars, Math.floor(room / perChar));
}

/** The card's SVG parts and the elements a live view updates: `{parts, card, bar, status, dur}`. */
export function nodeCard({ title = '', sub = '', status = '', duration = '' } = {}) {
  const card = s('rect', { class: 'node-card', width: NODE_W, height: NODE_H, rx: 10 });
  const bar = s('rect', { class: 'node-bar', x: 0, y: 12, width: 4, height: NODE_H - 24, rx: 2 });
  const titleEl = s('text', { class: 'node-title', x: INSET, y: 24 }, truncate(title, fitChars(duration, TITLE_CH)));
  const dur = s('text', { class: 'node-dur', x: RIGHT, y: 24, 'text-anchor': 'end' }, duration);
  const subEl = s('text', { class: 'node-sub', x: INSET, y: 44 }, truncate(sub, fitChars(status, SUB_CH)));
  const statusEl = s('text', { class: 'node-status', x: RIGHT, y: 44, 'text-anchor': 'end' }, status);
  return { parts: [card, bar, titleEl, dur, subEl, statusEl], card, bar, title: titleEl, sub: subEl, status: statusEl, dur };
}

/** Arrowheads for the edges: `dag-arrow` for every edge, `dag-arrow-hot` for the path to a failure (CSS picks one). */
export function arrowDefs() {
  const head = (id) => s('marker', { id, viewBox: '0 0 8 8', refX: 7.5, refY: 4, markerWidth: 7, markerHeight: 7, orient: 'auto-start-reverse' },
    s('path', { class: id, d: 'M0,0.5 L8,4 L0,7.5 Z' }));
  return s('defs', {}, head('dag-arrow'), head('dag-arrow-hot'));
}
