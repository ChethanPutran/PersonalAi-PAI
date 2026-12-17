// A minimal stand-in for the browser DOM, enough for dom.js s()/h() and the chart builders to run under node:test.
// serialize() prints a node as markup with attributes in insertion order, so two builds compare byte for byte.

class FakeNode {}

class FakeText extends FakeNode {
  constructor(text) { super(); this.text = String(text); }
  get textContent() { return this.text; }
}

class FakeElement extends FakeNode {
  constructor(tag) {
    super();
    this.tagName = tag;
    this.attrs = new Map();
    this.children = [];
    this.listeners = [];
    this.dataset = {};
    this.style = {};
    const self = this;
    this.classList = {
      add(c) { const cur = (self.attrs.get('class') || '').split(' ').filter(Boolean); if (!cur.includes(c)) cur.push(c); self.attrs.set('class', cur.join(' ')); },
      contains(c) { return (self.attrs.get('class') || '').split(' ').includes(c); },
    };
  }
  setAttribute(k, v) { this.attrs.set(k, String(v)); }
  getAttribute(k) { return this.attrs.has(k) ? this.attrs.get(k) : null; }
  append(...nodes) { for (const n of nodes) this.children.push(n instanceof FakeNode ? n : new FakeText(n)); }
  addEventListener(type, fn) { this.listeners.push([type, fn]); }
  set textContent(v) { this.children = [new FakeText(v)]; }
  get textContent() { return this.children.map((c) => c.textContent).join(''); }
  querySelectorAll(tag) {
    const out = [];
    const walk = (n) => { for (const c of n.children) { if (c instanceof FakeElement) { if (c.tagName === tag) out.push(c); walk(c); } } };
    walk(this);
    return out;
  }
}

/** Install the fake as globalThis.document/Node; look = 'quiet' | 'hud' | undefined (no attribute). */
export function installFakeDom(look) {
  globalThis.Node = FakeNode;
  globalThis.document = {
    documentElement: { dataset: look ? { look } : {} },
    createElement: (tag) => new FakeElement(tag),
    createElementNS: (_ns, tag) => new FakeElement(tag),
    createTextNode: (t) => new FakeText(t),
  };
}

export function serialize(n) {
  if (n instanceof FakeText) return n.text.replace(/&/g, '&amp;').replace(/</g, '&lt;');
  const attrs = [...n.attrs].map(([k, v]) => ` ${k}="${v.replace(/"/g, '&quot;')}"`).join('');
  return `<${n.tagName}${attrs}>${n.children.map(serialize).join('')}</${n.tagName}>`;
}
