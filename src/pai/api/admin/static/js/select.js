// One styled dropdown list for every dropdown in the admin console: <select class="select|input"> and text inputs with a <datalist>
// (the model fields). The browser's own popups cannot be styled, so they are replaced; the controls themselves stay exactly where
// they are, so labels, focus, disabled, hidden, programmatic .value, and the change/input events all keep working, and the closed
// look is the one from hud.css. Touch-first devices keep the native <select> picker, which is the better one there.
import { step, edge, jump, typeahead, place, filterItems } from './select_model.js';

const SELECT = 'select.select, select.input';
let installed = false;
let current = null;      // the open list: { kind, anchor, pop, items, active, navigated, typed, timer, all }
let quiet = false;       // true while we dispatch input/change ourselves (the combo's own input listener must not reopen the list)
let seq = 0;

const touchFirst = () => !!window.matchMedia?.('(pointer: coarse)').matches;
const eligibleSelect = (sel) => sel && sel.matches?.(SELECT) && !sel.multiple && !(sel.size > 1) && !sel.disabled && !touchFirst();
const comboOf = (el) => (el && el.matches?.('input[data-dd-list]') && !el.disabled && !el.readOnly ? el : null);
const datalistOf = (input) => document.getElementById(input.dataset.ddList);

// ----------------------------------------------------------------------- sources: what a list shows
function selectItems(select) {
  const out = [];
  const add = (o, disabled) => out.push({ option: o, value: o.value, label: o.textContent, disabled: o.disabled || disabled, selected: o.selected });
  for (const node of select.children) {
    if (node.tagName === 'OPTGROUP') { out.push({ group: node.label }); for (const o of node.children) if (o.tagName === 'OPTION') add(o, node.disabled); }
    else if (node.tagName === 'OPTION') add(node, false);
  }
  return out;
}

function comboItems(input) {
  const dl = datalistOf(input);
  return dl ? [...dl.options].map((o) => ({ value: o.value, label: o.textContent && o.textContent !== o.value ? o.textContent : '', disabled: o.disabled })) : [];
}

// ----------------------------------------------------------------------- the list
function render(items, kind, anchor) {
  const pop = document.createElement('div');
  pop.className = 'dd-pop'; pop.setAttribute('role', 'listbox'); pop.id = `dd-pop-${++seq}`;
  const name = anchor.getAttribute('aria-label') || anchor.id;
  if (name) pop.setAttribute('aria-label', name);
  const rows = [];                                      // one per choosable option: {el, ...item, index}
  for (const it of items) {
    if (it.group !== undefined) { const g = document.createElement('div'); g.className = 'dd-group'; g.textContent = it.group; pop.append(g); continue; }
    const el = document.createElement('div');
    el.className = 'dd-opt'; el.setAttribute('role', 'option'); el.id = `${pop.id}-${rows.length}`;
    const selected = kind === 'select' ? it.selected : it.value === anchor.value;
    el.setAttribute('aria-selected', String(!!selected));
    if (it.disabled) el.setAttribute('aria-disabled', 'true');
    const main = document.createElement('span'); main.className = 'dd-main'; main.textContent = kind === 'select' ? it.label : it.value;
    el.append(main);
    if (kind === 'combo' && it.label) { const sub = document.createElement('span'); sub.className = 'dd-sub'; sub.textContent = it.label; el.append(sub); }
    const row = { ...it, el, index: rows.length };
    el.addEventListener('mousemove', () => { if (!row.disabled) setActive(row.index, false); });
    el.addEventListener('click', () => choose(row.index));
    rows.push(row); pop.append(el);
  }
  if (!rows.length) { const e = document.createElement('div'); e.className = 'dd-empty'; e.textContent = 'No matches'; pop.append(e); }
  pop.addEventListener('mousedown', (ev) => ev.preventDefault());           // keep focus on the control
  return { pop, rows };
}

function openFor(kind, anchor) {
  close();
  const all = kind === 'select' ? selectItems(anchor) : comboItems(anchor);
  current = { kind, anchor, all, pop: null, items: [], active: -1, navigated: false, typed: '', timer: 0 };
  show(all);
  if (kind === 'select') setActive(Math.max(0, anchor.selectedIndex), true);
  else { const at = current.items.findIndex((r) => r.value === anchor.value); if (at >= 0) setActive(at, true); }
}

/** (Re)draw the list for `items`; keeps the same anchor. */
function show(items) {
  const c = current;
  if (c.pop) c.pop.remove();
  const { pop, rows } = render(items, c.kind, c.anchor);
  document.body.append(pop);
  c.pop = pop; c.items = rows; c.active = -1;
  c.anchor.setAttribute('aria-expanded', 'true'); c.anchor.setAttribute('aria-controls', pop.id); c.anchor.setAttribute('aria-haspopup', 'listbox');
  reposition();
}

function reposition() {
  if (!current) return;
  const { anchor, pop } = current;
  pop.style.maxHeight = 'none'; pop.style.left = '0px'; pop.style.top = '0px';
  const p = place({ rect: anchor.getBoundingClientRect(), viewport: { w: window.innerWidth, h: window.innerHeight }, popupH: pop.scrollHeight });
  pop.style.left = `${p.left}px`; pop.style.top = `${p.top}px`; pop.style.minWidth = `${p.width}px`; pop.style.maxHeight = `${p.maxHeight}px`;
  pop.classList.toggle('up', p.up);
}

function setActive(index, scroll) {
  if (!current) return;
  const it = current.items[index];
  if (!it) return;
  current.items.forEach((x) => x.el.classList.toggle('active', x === it));
  current.active = index;
  current.anchor.setAttribute('aria-activedescendant', it.el.id);
  if (scroll) it.el.scrollIntoView({ block: 'nearest' });
}

function fire(el) {
  quiet = true;
  try { el.dispatchEvent(new Event('input', { bubbles: true })); el.dispatchEvent(new Event('change', { bubbles: true })); } finally { quiet = false; }
}

function choose(index) {
  if (!current) return;
  const { kind, anchor } = current;
  const it = current.items[index];
  if (!it || it.disabled) return;
  close();
  anchor.focus();
  if (kind === 'select') {
    const at = Array.prototype.indexOf.call(anchor.options, it.option);
    if (anchor.selectedIndex !== at) { anchor.selectedIndex = at; fire(anchor); }
  } else if (anchor.value !== it.value) { anchor.value = it.value; fire(anchor); }
}

function close() {
  if (!current) return;
  const { anchor, pop, timer } = current;
  clearTimeout(timer);
  pop.remove();
  anchor.setAttribute('aria-expanded', 'false'); anchor.removeAttribute('aria-activedescendant'); anchor.removeAttribute('aria-controls');
  current = null;
}

// ----------------------------------------------------------------------- events
function onKey(e) {
  if (current) {
    if (e.target !== current.anchor) { close(); return; }
    const opts = current.items.map((i) => ({ label: i.kind === 'combo' ? i.value : (i.label || i.value), disabled: i.disabled }));
    const at = current.active;
    const move = (i) => { if (i >= 0) { current.navigated = true; setActive(i, true); } e.preventDefault(); };
    const combo = current.kind === 'combo';
    switch (e.key) {
      case 'ArrowDown': return move(at < 0 ? edge(opts, 'first') : step(opts, at, 1));
      case 'ArrowUp': return move(at < 0 ? edge(opts, 'last') : step(opts, at, -1));
      case 'Home': if (combo) return; return move(edge(opts, 'first'));
      case 'End': if (combo) return; return move(edge(opts, 'last'));
      case 'PageDown': return move(jump(opts, Math.max(at, 0), 1));
      case 'PageUp': return move(jump(opts, Math.max(at, 0), -1));
      case 'Enter':
        if (combo && !current.navigated) { close(); return; }                 // nothing picked: Enter behaves as it always did
        e.preventDefault(); choose(at); return;
      case ' ':
        if (combo) return;                                                    // a space is text in a text field
        e.preventDefault(); choose(at); return;
      case 'Escape': e.preventDefault(); e.stopPropagation(); close(); return;
      case 'Tab': close(); return;
      default:
        if (!combo && e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
          clearTimeout(current.timer);
          current.typed += e.key; current.timer = setTimeout(() => { if (current) current.typed = ''; }, 700);
          move(typeahead(current.items.map((i) => ({ label: i.label || i.value, disabled: i.disabled })), current.typed, at));
        }
    }
    return;
  }
  const select = e.target?.closest?.(SELECT);
  if (eligibleSelect(select) && (e.key === 'Enter' || e.key === ' ' || e.key === 'F4' || (e.altKey && e.key === 'ArrowDown'))) { e.preventDefault(); openFor('select', select); return; }
  const combo = comboOf(e.target);
  if (combo && (e.key === 'ArrowDown' || (e.altKey && e.key === 'ArrowDown'))) { e.preventDefault(); openFor('combo', combo); }
}

function onInput(e) {
  const combo = comboOf(e.target);
  if (quiet || !combo) return;
  if (!current || current.anchor !== combo) openFor('combo', combo);
  const shown = filterItems(current.all, combo.value);
  show(shown);
  current.navigated = false;
}

/** Take the native popup away from `input[list]`: remember the datalist, drop the attribute (a browser shows its own popup only for it). */
function upgradeCombos(root) {
  const inputs = [];
  if (root.matches?.('input[list]')) inputs.push(root);
  root.querySelectorAll?.('input[list]').forEach((i) => inputs.push(i));
  for (const i of inputs) {
    const dl = i.list;
    if (dl && dl.tagName === 'DATALIST') { i.dataset.ddList = dl.id; i.removeAttribute('list'); i.setAttribute('role', 'combobox'); i.setAttribute('aria-autocomplete', 'list'); }
  }
}

export function installSelects() {
  if (installed || typeof document === 'undefined') return;
  installed = true;
  document.addEventListener('mousedown', (e) => {
    if (e.button !== 0) return;
    const select = e.target?.closest?.(SELECT);
    const combo = comboOf(e.target);
    if (current && !current.pop.contains(e.target) && select !== current.anchor && combo !== current.anchor) close();
    if (eligibleSelect(select)) {
      e.preventDefault();                                // no native popup, and no focus either: both by hand
      select.focus();
      if (current && current.anchor === select) close(); else openFor('select', select);
    } else if (combo && !(current && current.anchor === combo)) openFor('combo', combo);     // a click in the field: all suggestions, caret as usual
  }, true);
  document.addEventListener('keydown', onKey, true);
  document.addEventListener('input', onInput, true);
  window.addEventListener('resize', () => close());
  window.addEventListener('scroll', (e) => { if (current && !current.pop.contains(e.target)) close(); }, true);
  document.addEventListener('focusout', (e) => { if (current && e.target === current.anchor) setTimeout(() => { if (current && document.activeElement !== current.anchor) close(); }, 0); });
  upgradeCombos(document);
  new MutationObserver((muts) => { for (const m of muts) for (const n of m.addedNodes) if (n.nodeType === 1) upgradeCombos(n); })
    .observe(document.documentElement, { childList: true, subtree: true });
}
