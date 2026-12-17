// Ask AI: a floating chat bot available on every admin tab. It reads traces, plans, graphs, diagnoses and device state
// through POST /system/ai/ask (SSE) and explains; it cannot change anything. The widget lives outside the routed views,
// so the conversation survives tab changes. Answers are rendered from parsed markdown DATA with textContent only.
import { h, clear } from './dom.js';
import { streamPost } from './api.js';
import { btn } from './ui.js';
import { icon } from './icons.js';
import { shortId } from './format.js';
import { initialState, begin, reduce, finish, historyFor, stepLabel, parseBlocks, suggestions, refLabel, HISTORY_KEY, snapshot, restore } from './ai_chat.js';
import { isQuiet } from './look.js';

// The request a route is about: #/traces/<id> or #/graph/<id>.
export function traceFromHash(hash) {
  const m = /^#\/?(traces|graph)\/([^/?#]+)/.exec(hash || '');
  return m ? decodeURIComponent(m[2]) : null;
}

// Copy text to the clipboard (the async API needs a secure context; the fallback covers plain http on a LAN).
async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch { /* fall through */ }
  const ta = h('textarea', { class: 'ai-copy-buffer', 'aria-hidden': 'true', tabindex: '-1' }); ta.value = text;
  document.body.append(ta); ta.select();
  let ok = false; try { ok = document.execCommand('copy'); } catch { ok = false; }
  ta.remove(); return ok;
}
function copyBtn(label, getText, title) {
  const b = btn(label, { size: 'sm', variant: 'ghost', ic: 'code', title: title || 'Copy' }); b.classList.add('ai-copy');
  b.addEventListener('click', async () => {
    const span = b.querySelector('span'); const old = span ? span.textContent : '';
    const ok = await copyText(getText());
    if (span) { span.textContent = ok ? 'Copied' : 'Copy failed'; setTimeout(() => { span.textContent = old; }, 1500); }
  });
  return b;
}

/** Forget the saved conversation (sign-out: the next person on this browser must not see it). */
export function forgetAiHistory() { try { localStorage.removeItem(HISTORY_KEY); } catch { /* storage unavailable */ } }

export function mountAiWidget(root, { navigate }) {
  let saved = { state: initialState(), traceId: null, open: false };
  try { saved = restore(localStorage.getItem(HISTORY_KEY)); } catch { /* storage unavailable */ }
  let state = saved.state; let traceId = traceFromHash(location.hash) || saved.traceId; let dismissed = null; let abort = null; let open = false;
  const save = () => { try { localStorage.setItem(HISTORY_KEY, JSON.stringify(snapshot(state, traceId, open))); } catch { /* full or blocked: keep working */ } };

  const transcript = h('div', { class: 'ai-transcript', id: 'ai-transcript', role: 'log', 'aria-live': 'polite', 'aria-label': 'Conversation' });
  const input = h('textarea', { class: 'input', id: 'ai-input', rows: '2', placeholder: 'Ask about an error, a request or a device…', 'aria-label': 'Your question',
    onkeydown: (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(input.value); } } });
  const sendBtn = btn('Send', { ic: 'chat', variant: 'primary', onclick: () => (state.busy ? stop() : send(input.value)) }); sendBtn.id = 'ai-send';
  const scope = h('div', { class: 'ai-scope', id: 'ai-scope' });
  const clearBtn = btn('', { ic: 'refresh', size: 'sm', variant: 'ghost', title: 'New conversation', onclick: () => { stop(); state = initialState(); render(); } });
  const closeBtn = btn('', { ic: 'close', size: 'sm', variant: 'ghost', title: 'Close (Esc)', onclick: () => toggle(false) });
  const panel = h('section', { class: 'ai-panel hidden', id: 'ai-panel', role: 'dialog', 'aria-label': 'Ask AI' },
    h('div', { class: 'ai-panel-head' }, isQuiet() ? h('span', { class: 'q-mark xs', 'aria-hidden': 'true' }, icon('sparkle')) : null, h('strong', {}, 'Ask AI'), h('span', { class: 'faint' }, 'read-only'), h('span', { class: 'topbar-spacer' }), clearBtn, closeBtn),
    scope, transcript, h('div', { class: 'ai-compose' }, input, sendBtn,
      isQuiet() ? h('p', { class: 'ai-note' }, 'Read-only: it explains and suggests, it changes nothing.') : null));
  const fab = h('button', { class: 'ai-fab', id: 'ai-fab', type: 'button', title: 'Ask AI about errors', 'aria-label': 'Ask AI', 'aria-expanded': 'false', onclick: () => toggle(!open) },
    isQuiet() ? [icon('sparkle'), h('span', { class: 'ai-fab-label' }, 'Ask AI')] : icon('chat'));
  root.append(fab, panel);

  function toggle(v) {
    open = v; panel.classList.toggle('hidden', !v); fab.classList.toggle('open', v); fab.setAttribute('aria-expanded', String(v));
    if (v) { followRoute(); render(); input.focus(); } else save();
  }
  // Following the page: opening a request or its graph scopes the bot to it, unless the user dismissed that scope.
  function followRoute() {
    const t = traceFromHash(location.hash);
    if (t && t !== dismissed && t !== traceId) { traceId = t; if (open) render(); }
  }
  window.addEventListener('hashchange', followRoute);
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && open && !e.defaultPrevented) toggle(false); });

  function renderScope() {
    clear(scope);
    if (!traceId) return;
    scope.append(h('span', { class: 'chip info' }, `About request ${shortId(traceId)}`),
      btn('', { ic: 'close', size: 'sm', title: 'Ask about everything, not this request', onclick: () => { dismissed = traceId; traceId = null; render(); } }),
      btn('Open in Graph', { size: 'sm', variant: 'ghost', onclick: () => navigate(`graph/${traceId}`) }));
  }

  function spans(list) {
    return list.map((sp) => (sp.t === 'b' ? h('strong', {}, sp.v) : sp.t === 'code' ? h('code', {}, sp.v) : sp.v));
  }
  function body(text) {
    return parseBlocks(text).map((b) => (b.type === 'code' ? h('div', { class: 'ai-code' }, copyBtn('Copy', () => b.text, 'Copy this code'), h('pre', { class: 'code' }, b.text))
      : b.type === 'ul' ? h('ul', {}, b.items.map((it) => h('li', {}, spans(it))))
      : b.type === 'h' ? h('h3', {}, spans(b.spans)) : h('p', {}, spans(b.spans))));
  }
  function message(m) {
    if (m.role === 'user') return h('div', { class: 'ai-msg user' }, h('div', { class: 'ai-bubble' }, m.text));
    const steps = (m.steps || []).length
      ? h('details', { class: 'ai-steps', open: m.status === 'working' }, h('summary', {}, m.status === 'working' ? 'Investigating…' : `Looked at ${m.steps.length} thing${m.steps.length === 1 ? '' : 's'}`),
        h('ul', {}, m.steps.map((s) => h('li', { class: s.ok === false ? 'bad' : '' }, `${s.ok === null ? '…' : s.ok ? '✓' : '✕'} ${stepLabel(s)}`, s.thought ? h('span', { class: 'faint' }, ` — ${s.thought}`) : null))))
      : null;
    return h('div', { class: `ai-msg assistant ${m.status || ''}` }, h('div', { class: 'ai-bubble' }, steps,
      m.status === 'working' && !m.text ? h('div', { class: 'faint' }, (m.steps || []).length ? '' : 'Thinking…') : h('div', { class: m.status === 'error' ? 'callout danger' : 'ai-answer' }, body(m.text)),
      m.status === 'done' && (m.refs || []).length ? h('div', { class: 'ai-refs' }, h('span', { class: 'faint' }, 'Code to look at:'),
        m.refs.map((r) => copyBtn(refLabel(r), () => refLabel(r), 'Copy this reference'))) : null,
      m.status === 'done' ? h('div', { class: 'ai-actions' }, copyBtn('Copy answer', () => m.text, 'Copy the whole answer as markdown')) : null));
  }
  function render() {
    renderScope(); clear(transcript); if (!state.busy) save(); if (!open) return;
    if (!state.messages.length) {
      transcript.append(h('div', { class: 'ai-empty' }, h('p', { class: 'faint' }, 'Try one of these:'),
        h('div', { class: 'row' }, suggestions(traceId).map((q) => h('button', { class: 'filter-chip', type: 'button', onclick: () => send(q) }, q)))));
    } else state.messages.forEach((m) => transcript.append(message(m)));
    sendBtn.querySelector('span').textContent = state.busy ? 'Stop' : 'Send';
    input.disabled = false;
    transcript.scrollTop = transcript.scrollHeight;
  }

  // What is on screen: the tab's title, route and visible text, so "what is this?" has an answer.
  function pageContext() {
    const view = document.getElementById('view');
    const text = (view?.innerText || '').replace(/\n{3,}/g, '\n\n').trim().slice(0, 8000);
    return { title: document.getElementById('page-title')?.textContent || '', route: location.hash || '', text };
  }

  async function send(text) {
    const q = String(text || '').trim();
    if (!q || state.busy) return;
    const history = historyFor(state.messages);
    input.value = ''; state = begin(state, q); render();
    abort = new AbortController();
    try {
      await streamPost('/system/ai/ask', { question: q, trace_id: traceId, history, page: pageContext() }, (ev) => {
        const data = typeof ev.data === 'string' ? safeJson(ev.data) : ev.data;
        if (['step', 'result', 'answer', 'error'].includes(ev.event)) { state = reduce(state, ev.event, data); render(); }
      }, abort.signal);
    } catch (e) {
      if (e?.name !== 'AbortError') state = reduce(state, 'error', { message: e?.message || 'The request failed.' });
    } finally {
      abort = null; state = finish(state); render();
    }
  }
  function stop() { abort?.abort(); }
  const safeJson = (t) => { try { return JSON.parse(t); } catch { return {}; } };

  if (saved.open) toggle(true);                       // the panel was open before the reload
  return {
    open(id) { if (id) { traceId = id; dismissed = null; } toggle(true); },
  };
}
