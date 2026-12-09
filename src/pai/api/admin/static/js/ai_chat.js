// Pure logic (no DOM) for the Ask AI tab: the conversation state, what is sent back as history, step labels, and a tiny
// markdown parser that returns DATA (blocks and spans) so the view builds DOM with textContent only (no raw HTML is ever built).

export const MAX_HISTORY = 10;
const SUGGEST_TRACE = ['Why did this fail?', 'What did each step do?', 'What should I change to fix it?'];
const SUGGEST_GENERAL = ['Why did the latest failed request fail?', 'Which requests failed recently, and do they share a cause?', 'Which devices look unhealthy?'];

export const suggestions = (traceId) => (traceId ? SUGGEST_TRACE : SUGGEST_GENERAL);

export function initialState() { return { messages: [], busy: false }; }

/** Add the admin's question and an empty assistant message that the stream fills in. */
export function begin(state, question) {
  return { busy: true, messages: [...state.messages, { role: 'user', text: question }, { role: 'assistant', text: '', steps: [], status: 'working' }] };
}

/** Fold one server event (step | result | answer | error) into the last assistant message. */
export function reduce(state, event, data = {}) {
  const messages = state.messages.slice();
  const last = { ...messages[messages.length - 1], steps: [...(messages[messages.length - 1].steps || [])] };
  if (event === 'step') last.steps.push({ tool: data.tool, args: data.args || {}, thought: data.thought || '', ok: null });
  else if (event === 'result') { const i = last.steps.map((s) => s.ok).lastIndexOf(null); if (i >= 0) last.steps[i] = { ...last.steps[i], ok: !!data.ok, chars: data.chars }; }
  else if (event === 'answer') { last.text = data.text || ''; last.refs = Array.isArray(data.refs) ? data.refs : []; last.status = 'done'; }
  else if (event === 'error') { last.text = data.message || 'Something went wrong.'; last.status = 'error'; }
  messages[messages.length - 1] = last;
  return { messages, busy: event === 'step' || event === 'result' };
}

/** The stream ended: nothing more will arrive. A message still `working` had no answer. */
export function finish(state) {
  const messages = state.messages.slice(); const last = messages[messages.length - 1];
  if (last && last.status === 'working') messages[messages.length - 1] = { ...last, text: last.text || 'No answer was returned.', status: 'error' };
  return { messages, busy: false };
}

/** What the server gets as history: finished turns only (an error or an unfinished turn is not conversation), the last few. */
export function historyFor(messages) {
  // a user turn whose answer failed is dropped with it, so roles keep alternating
  const out = [];
  for (let i = 0; i < messages.length; i++) {
    const m = messages[i];
    if (m.role === 'user' && messages[i + 1]?.status === 'done') out.push({ role: 'user', content: m.text }, { role: 'assistant', content: messages[i + 1].text });
  }
  return out.slice(-MAX_HISTORY);
}

const LABELS = {
  list_traces: () => 'Listed recent requests',
  trace_steps: (a) => `Read the steps of ${a.trace_id ? `request ${String(a.trace_id).slice(0, 8)}` : 'a request'}`,
  trace_errors: (a) => `Read the errors of ${a.trace_id ? `request ${String(a.trace_id).slice(0, 8)}` : 'a request'}`,
  trace_graph: (a) => `Read the causal graph of ${a.trace_id ? `request ${String(a.trace_id).slice(0, 8)}` : 'a request'}`,
  diagnose: (a) => `Ran the diagnosis on ${a.trace_id ? `request ${String(a.trace_id).slice(0, 8)}` : 'a request'}`,
  devices: () => 'Looked at the devices and their plugins',
};
export const stepLabel = (step) => (LABELS[step.tool] ? LABELS[step.tool](step.args || {}) : `Called ${step.tool}`);

// ---- markdown subset: paragraphs, "- " lists, ``` fences, "#" headings, **bold**, `code`
/** `path:line` for a code reference chip, and the text a Copy button puts on the clipboard. */
export function refLabel(r) { return r.line ? `${r.path}:${r.line}` : r.path; }

export function inline(text) {
  const out = []; const re = /(\*\*[^*]+\*\*|`[^`]+`)/g; let last = 0; let m;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push({ t: 'text', v: text.slice(last, m.index) });
    out.push(m[0].startsWith('**') ? { t: 'b', v: m[0].slice(2, -2) } : { t: 'code', v: m[0].slice(1, -1) });
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push({ t: 'text', v: text.slice(last) });
  return out;
}

export function parseBlocks(text) {
  const blocks = []; const lines = String(text || '').replace(/\r\n?/g, '\n').split('\n'); let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (/^\s*```/.test(line)) { const code = []; i++; while (i < lines.length && !/^\s*```/.test(lines[i])) code.push(lines[i++]); i++; blocks.push({ type: 'code', text: code.join('\n') }); continue; }
    if (/^\s*[-*]\s+/.test(line)) { const items = []; while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) items.push(inline(lines[i++].replace(/^\s*[-*]\s+/, ''))); blocks.push({ type: 'ul', items }); continue; }
    const h = line.match(/^#{1,4}\s+(.*)$/);
    if (h) { blocks.push({ type: 'h', spans: inline(h[1]) }); i++; continue; }
    if (!line.trim()) { i++; continue; }
    const para = []; while (i < lines.length && lines[i].trim() && !/^\s*(```|[-*]\s+|#{1,4}\s)/.test(lines[i])) para.push(lines[i++]);
    blocks.push({ type: 'p', spans: inline(para.join(' ')) });
  }
  return blocks;
}

// ---- saving the conversation across page reloads (browser localStorage; cleared on sign-out) ----
export const HISTORY_KEY = 'pai.admin.ai.v1';
const KEEP_MESSAGES = 40; const KEEP_CHARS = 12000;

/** What gets saved: the last messages, trimmed. Never a turn still working (no answer yet). */
export function snapshot(state, traceId, open) {
  const messages = state.messages.filter((m) => m.status !== 'working').slice(-KEEP_MESSAGES).map((m) => ({
    role: m.role, text: String(m.text || '').slice(0, KEEP_CHARS), status: m.status || (m.role === 'user' ? undefined : 'done'),
    steps: (m.steps || []).slice(0, 20).map((x) => ({ tool: x.tool, args: x.args || {}, thought: x.thought || '', ok: x.ok === null ? false : x.ok, chars: x.chars })),
    refs: Array.isArray(m.refs) ? m.refs.slice(0, 12) : undefined }));
  while (messages.length && messages[0].role !== 'user') messages.shift();       // roles must start with a question
  while (messages.length && messages[messages.length - 1].role === 'user') messages.pop();   // a question whose answer never came
  return { v: 1, messages, traceId: traceId || null, open: !!open };
}

/** Read a saved snapshot back; anything malformed gives a fresh conversation. */
export function restore(raw) {
  try {
    const d = typeof raw === 'string' ? JSON.parse(raw) : raw;
    if (!d || d.v !== 1 || !Array.isArray(d.messages)) return { state: initialState(), traceId: null, open: false };
    const messages = d.messages.filter((m) => m && (m.role === 'user' || m.role === 'assistant') && typeof m.text === 'string');
    return { state: { messages, busy: false }, traceId: typeof d.traceId === 'string' ? d.traceId : null, open: !!d.open };
  } catch { return { state: initialState(), traceId: null, open: false }; }
}
