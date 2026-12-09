// Ask AI tab: a read-only troubleshooting assistant. It reads traces, plans, graphs, diagnoses and device state through
// POST /system/ai/ask (SSE) and explains; it cannot change anything. Answers are rendered from parsed markdown DATA with
// textContent only; no raw HTML is ever built.
import { h, clear } from '../dom.js';
import { streamPost } from '../api.js';
import { btn, pageHead } from '../ui.js';
import { shortId } from '../format.js';
import { initialState, begin, reduce, finish, historyFor, stepLabel, parseBlocks, suggestions } from '../ai_chat.js';

export async function mount(container, ctx) {
  let alive = true; let state = initialState(); let traceId = ctx.param || null; let abort = null;

  const transcript = h('div', { class: 'ai-transcript', id: 'ai-transcript', role: 'log', 'aria-live': 'polite', 'aria-label': 'Conversation' });
  const input = h('textarea', { class: 'input', id: 'ai-input', rows: '2', placeholder: 'Ask about an error, a request or a device…', 'aria-label': 'Your question',
    onkeydown: (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(input.value); } } });
  const sendBtn = btn('Send', { ic: 'chat', variant: 'primary', onclick: () => (state.busy ? stop() : send(input.value)) }); sendBtn.id = 'ai-send';
  const scope = h('div', { class: 'ai-scope', id: 'ai-scope' });
  const clearBtn = btn('New conversation', { size: 'sm', variant: 'ghost', onclick: () => { stop(); state = initialState(); render(); } });

  container.append(h('div', { class: 'page' }, pageHead('Ask AI', 'Ask about errors like you would ask a colleague. It reads traces, plans, causal graphs, diagnoses and device state, and explains what it finds. It is read-only: it cannot change, run or approve anything.', clearBtn),
    h('div', { class: 'card ai-card' }, scope, transcript, h('div', { class: 'ai-compose' }, input, sendBtn))));

  function renderScope() {
    clear(scope);
    if (!traceId) return;
    scope.append(h('span', { class: 'chip info' }, `About request ${shortId(traceId)}`),
      btn('', { ic: 'close', size: 'sm', title: 'Ask about everything, not this request', onclick: () => { traceId = null; ctx.replace?.('ai'); renderScope(); render(); } }),
      btn('Open in Graph', { size: 'sm', variant: 'ghost', onclick: () => ctx.navigate(`graph/${traceId}`) }));
  }

  function spans(list) {
    return list.map((sp) => (sp.t === 'b' ? h('strong', {}, sp.v) : sp.t === 'code' ? h('code', {}, sp.v) : sp.v));
  }
  function body(text) {
    return parseBlocks(text).map((b) => (b.type === 'code' ? h('pre', { class: 'code' }, b.text)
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
      m.status === 'working' && !m.text ? h('div', { class: 'faint' }, (m.steps || []).length ? '' : 'Thinking…') : h('div', { class: m.status === 'error' ? 'callout danger' : 'ai-answer' }, body(m.text))));
  }
  function render() {
    renderScope(); clear(transcript);
    if (!state.messages.length) {
      transcript.append(h('div', { class: 'ai-empty' }, h('p', { class: 'faint' }, 'Try one of these:'),
        h('div', { class: 'row' }, suggestions(traceId).map((q) => h('button', { class: 'filter-chip', type: 'button', onclick: () => send(q) }, q)))));
    } else state.messages.forEach((m) => transcript.append(message(m)));
    sendBtn.querySelector('span').textContent = state.busy ? 'Stop' : 'Send';
    input.disabled = false;
    transcript.scrollTop = transcript.scrollHeight;
  }

  async function send(text) {
    const q = String(text || '').trim();
    if (!q || state.busy) return;
    const history = historyFor(state.messages);
    input.value = ''; state = begin(state, q); render();
    abort = new AbortController();
    try {
      await streamPost('/system/ai/ask', { question: q, trace_id: traceId, history }, (ev) => {
        if (!alive) return;
        const data = typeof ev.data === 'string' ? safeJson(ev.data) : ev.data;
        if (['step', 'result', 'answer', 'error'].includes(ev.event)) { state = reduce(state, ev.event, data); render(); }
      }, abort.signal);
    } catch (e) {
      if (alive && e?.name !== 'AbortError') state = reduce(state, 'error', { message: e?.message || 'The request failed.' });
    } finally {
      abort = null; if (alive) { state = finish(state); render(); }
    }
  }
  function stop() { abort?.abort(); }
  const safeJson = (t) => { try { return JSON.parse(t); } catch { return {}; } };

  render();
  return { unmount() { alive = false; stop(); } };
}
