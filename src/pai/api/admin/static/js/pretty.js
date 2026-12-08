// Pretty-printing for trace attributes: pure helpers (unit tested) + a small collapsible JSON tree renderer.
import { h } from './dom.js';

/** Parse `text` as a JSON object/array, else return undefined (numbers/words stay text). */
export function tryParseJson(text) {
  if (typeof text !== 'string') return undefined;
  const t = text.trim();
  if (!(t.startsWith('{') && t.endsWith('}')) && !(t.startsWith('[') && t.endsWith(']'))) return undefined;
  try { return JSON.parse(t); } catch { return undefined; }
}

/** Expand strings that themselves hold JSON (a model reply, a nested payload) so they print as structure. */
export function deepParse(value, depth = 0) {
  if (depth > 6) return value;
  if (typeof value === 'string') { const p = tryParseJson(value); return p === undefined ? value : deepParse(p, depth + 1); }
  if (Array.isArray(value)) return value.map((v) => deepParse(v, depth + 1));
  if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, deepParse(v, depth + 1)]));
  return value;
}

/** The exact text of the value, unformatted: what the backend stored. */
export function rawText(value) {
  return typeof value === 'string' ? value : JSON.stringify(value);
}

/** Indented text of the value (JSON inside strings expanded, real newlines kept in plain strings). */
export function prettyText(value) {
  const v = deepParse(value);
  return typeof v === 'string' ? v : JSON.stringify(v, null, 2);
}

const isContainer = (v) => v !== null && typeof v === 'object';

function leaf(v) {
  if (v === null) return h('span', { class: 'jt-null' }, 'null');
  if (typeof v === 'string') return v.includes('\n') ? h('pre', { class: 'jt-str jt-multi' }, v) : h('span', { class: 'jt-str' }, v === '' ? '""' : v);
  if (typeof v === 'number') return h('span', { class: 'jt-num' }, String(v));
  if (typeof v === 'boolean') return h('span', { class: 'jt-bool' }, String(v));
  return h('span', {}, String(v));
}

function node(key, v, depth) {
  const label = key == null ? null : h('span', { class: 'jt-key' }, `${key}`);
  if (!isContainer(v)) return h('div', { class: 'jt-row' }, label, label ? h('span', { class: 'jt-sep' }, ': ') : null, leaf(v));
  const entries = Array.isArray(v) ? v.map((x, i) => [i, x]) : Object.entries(v);
  const open = Array.isArray(v) ? '[' : '{'; const close = Array.isArray(v) ? ']' : '}';
  if (!entries.length) return h('div', { class: 'jt-row' }, label, label ? h('span', { class: 'jt-sep' }, ': ') : null, h('span', { class: 'jt-null' }, open + close));
  const summary = h('summary', {}, label, label ? h('span', { class: 'jt-sep' }, ': ') : null,
    h('span', { class: 'jt-meta' }, Array.isArray(v) ? `[${entries.length}]` : `{${entries.length}}`));
  const d = h('details', { class: 'jt-node' }, summary, h('div', { class: 'jt-children' }, entries.map(([k, x]) => node(k, x, depth + 1))));
  if (depth < 3) d.open = true;
  return d;
}

/** A collapsible, coloured tree for any value (JSON-in-strings expanded). */
export function jsonTree(value) {
  const v = deepParse(value);
  return h('div', { class: 'jt' }, node(null, v, 0));
}

// ---- values the backend cut ("…[+N, full:REF]"): find them, fetch the complete text, put it back ----
const CUT = /…\[\+(\d+)(?:, full:([0-9a-f]{16}))?\]$/;

/** {cut, more, ref} for a string ending in the backend's cut marker, else null. `ref` is absent for old traces. */
export function cutInfo(str) {
  if (typeof str !== 'string') return null;
  const m = CUT.exec(str);
  return m ? { more: Number(m[1]), ref: m[2] || null, text: str.slice(0, m.index) } : null;
}

/** Every distinct reference to a complete text inside `value` (strings, objects, arrays). */
export function collectRefs(value, out = new Set(), depth = 0) {
  if (depth > 12) return out;
  if (typeof value === 'string') { const c = cutInfo(value); if (c?.ref) out.add(c.ref); }
  else if (Array.isArray(value)) value.forEach((v) => collectRefs(v, out, depth + 1));
  else if (value && typeof value === 'object') Object.values(value).forEach((v) => collectRefs(v, out, depth + 1));
  return out;
}

/** A copy of `value` where each cut string whose full text is in `texts` ({ref: text}) is replaced by it. */
export function restoreFull(value, texts, depth = 0) {
  if (depth > 12) return value;
  if (typeof value === 'string') { const c = cutInfo(value); return c?.ref && texts[c.ref] != null ? texts[c.ref] : value; }
  if (Array.isArray(value)) return value.map((v) => restoreFull(v, texts, depth + 1));
  if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, restoreFull(v, texts, depth + 1)]));
  return value;
}
