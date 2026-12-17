// Tiny DOM helpers. Elements are built with createElement + textContent — never from HTML
// strings — so nothing from the API (task names, errors, ids) can ever inject markup.
const SVG_NS = 'http://www.w3.org/2000/svg';

function apply(el, attrs) {
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === false || v == null) continue;
    if (k === 'class') el.setAttribute('class', v);
    else if (k.startsWith('on') && typeof v === 'function') { const type = k.slice(2).toLowerCase(); el.addEventListener(type, v); (el.__on ||= []).push([type, v]); }
    else if (k === 'dataset') Object.assign(el.dataset, v);
    else if (k === 'text') el.textContent = v;
    else if (k === 'value') el.value = v;
    else if (v === true) el.setAttribute(k, '');
    else el.setAttribute(k, String(v));
  }
}

function append(el, children) {
  for (const c of children.flat(Infinity)) {
    if (c == null || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
}

export function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  apply(el, attrs);
  append(el, children);
  return el;
}

export function s(tag, attrs, ...children) {
  const el = document.createElementNS(SVG_NS, tag);
  apply(el, attrs);
  append(el, children);
  return el;
}

/** Run `rebuild` (which empties and refills `el`) without losing where the user had scrolled to.
 *  Emptying a scroll container collapses its height, which resets scrollTop to 0 — this puts it back
 *  (the browser clamps it if the new content is shorter). Returns whatever `rebuild` returns. */
export function preserveScroll(el, rebuild) {
  const top = el.scrollTop;
  const left = el.scrollLeft;
  const out = rebuild();
  el.scrollTop = top;
  el.scrollLeft = left;
  return out;
}

export function clear(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
  return el;
}

export function debounce(fn, ms) {
  let t = null;
  const wrapped = (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
  wrapped.cancel = () => clearTimeout(t);
  return wrapped;
}

/** Make `oldNode`'s subtree match `newNode`'s by changing only what differs (text, attributes, added/removed children),
 *  so a poll can refresh a page without rebuilding it: scroll, focus, hover and tooltips survive. Listeners are moved over
 *  too (kept elements get the new element's listeners), so a handler may close over the row it was built for. An element
 *  that is busy (`aria-busy`) keeps its disabled state until the action ends. */
export function morph(oldNode, newNode) {
  if (oldNode.nodeType !== newNode.nodeType || oldNode.nodeName !== newNode.nodeName || oldNode.namespaceURI !== newNode.namespaceURI) {
    oldNode.replaceWith(newNode);
    return newNode;
  }
  if (oldNode.nodeType === 3 || oldNode.nodeType === 8) {
    if (oldNode.nodeValue !== newNode.nodeValue) oldNode.nodeValue = newNode.nodeValue;
    return oldNode;
  }
  const busy = oldNode.getAttribute('aria-busy') === 'true';
  const keep = (name) => name === 'data-label' || (busy && (name === 'disabled' || name === 'aria-busy'));   // data-label is added by the phone-table watcher
  for (const a of [...oldNode.attributes]) if (!newNode.hasAttribute(a.name) && !keep(a.name)) oldNode.removeAttribute(a.name);
  // A style attribute written with setAttribute is refused by the admin CSP (style-src 'self'); CSSOM writes are allowed,
  // so styles set through el.style (chart bars, meters) are copied that way or a refresh would leave them stale.
  for (const a of newNode.attributes) {
    if (keep(a.name) || oldNode.getAttribute(a.name) === a.value) continue;
    if (a.name === 'style' && oldNode.style) oldNode.style.cssText = a.value; else oldNode.setAttribute(a.name, a.value);
  }
  for (const [type, fn] of oldNode.__on || []) oldNode.removeEventListener(type, fn);
  for (const [type, fn] of newNode.__on || []) oldNode.addEventListener(type, fn);
  oldNode.__on = newNode.__on;
  const want = [...newNode.childNodes];
  const have = [...oldNode.childNodes];
  want.forEach((w, i) => { if (have[i]) morph(have[i], w); else oldNode.append(w); });
  for (let i = want.length; i < have.length; i++) have[i].remove();
  return oldNode;
}

/** Refresh `target` in place: `fill(out)` appends the new content to `out` (an empty copy of `target`), then `target` is
 *  morphed to match. Replaces `clear(target)` + `target.append(...)` in a render function. */
export function patchInto(target, fill) {
  const out = target.cloneNode(false);
  fill(out);
  morph(target, out);
}
