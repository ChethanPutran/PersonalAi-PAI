// LLM test window: send one prompt through the real LLM router (a role from llm_routes, or any model id) and see exactly what
// was asked, what went over the wire, the raw reply, the timing and the tokens. Non-streaming, admin only.
import { h, clear } from '../dom.js';
import { get, post } from '../api.js';
import { streamAndVoiceCards } from './stream_voice.js';
import { btn, busy, toast, callout, pageHead, codeBlock, copyTextButton, emptyState } from '../ui.js';
import { reasoningOf, historyLabel, summaryChips, hintFor, pretty, roleLabel } from '../llm_test_model.js';

export async function mount(container, ctx) {
  let alive = true;
  const page = h('div', { class: 'page llmtest-page' });
  container.append(page);

  let info = { roles: [] }; let names = [];
  try { info = await get('/admin/test/llm/info'); } catch (e) { page.append(pageHead('LLM test', ''), callout('danger', `Could not load the LLM routes: ${e.message}`)); return { unmount() { alive = false; } }; }
  try { names = ((await get('/system/models')).llm || []).map((m) => m.name); } catch { names = []; }          // only for suggestions
  if (!alive) return { unmount() {} };

  let voice = { available: false, reason: 'Voice status could not be read.' };
  try { voice = await get('/admin/test/voice-status'); } catch { /* the cards say voice is unavailable */ }
  if (!alive) return { unmount() {} };
  const extra = streamAndVoiceCards(voice);

  const history = [];                                              // newest first, this visit only
  const roleOf = (role) => info.roles.find((r) => r.role === role) || { role, provider: '', model: '' };

  // ------------------------------------------------------------------ form
  const role = h('select', { class: 'select', id: 'llm-role', 'aria-label': 'Role', onchange: () => syncThinking() },
    info.roles.map((r) => h('option', { value: r.role }, roleLabel(r))));
  const model = h('input', { class: 'input', id: 'llm-model', list: 'llm-model-list', autocomplete: 'off', spellcheck: 'false', placeholder: 'blank = the role’s model', 'aria-label': 'Model override' });
  const datalist = h('datalist', { id: 'llm-model-list' }, names.map((n) => h('option', { value: n })));
  const system = h('textarea', { class: 'textarea', id: 'llm-system', rows: 3, maxlength: 8000, placeholder: 'optional system prompt', 'aria-label': 'System prompt' });
  const prompt = h('textarea', { class: 'textarea', id: 'llm-user', rows: 6, maxlength: 8000, 'aria-label': 'Prompt' }, 'In one sentence, what is a DAG?');
  const temperature = h('input', { class: 'input', id: 'llm-temp', type: 'number', min: '0', max: '2', step: '0.1', value: '0.2', 'aria-label': 'Temperature' });
  const maxTokens = h('input', { class: 'input', id: 'llm-max', type: 'number', min: '1', max: '8192', step: '1', value: '512', 'aria-label': 'Max tokens' });
  const thinking = h('select', { class: 'select', id: 'llm-thinking', 'aria-label': 'Thinking' },
    h('option', { value: '' }, 'use the setting'), h('option', { value: 'on' }, 'on'), h('option', { value: 'off' }, 'off'));
  const thinkingHint = h('span', { class: 'hint' });
  function syncThinking() {
    const r = roleOf(role.value); const local = (r.provider_kind || r.provider) === 'local';
    thinking.disabled = !local;
    thinkingHint.textContent = local ? `llm_providers.${r.provider}.thinking is currently ${r.thinking ? 'on' : 'off'}` : 'only a local-kind provider has a thinking switch';
  }
  syncThinking();

  const send = btn('Send', { variant: 'primary', ic: 'play', onclick: () => run() });
  const form = h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Request'), h('span', { class: 'sub' }, 'one real call through the LLM router')),
    h('div', { class: 'card-body stack' },
      h('div', { class: 'field' }, h('label', { for: 'llm-role' }, 'Role (llm_routes)'), role),
      h('div', { class: 'field' }, h('label', { for: 'llm-model' }, 'Model override (optional)'), model, datalist),
      h('div', { class: 'field' }, h('label', { for: 'llm-system' }, 'System prompt'), system),
      h('div', { class: 'field' }, h('label', { for: 'llm-user' }, 'Prompt'), prompt),
      h('div', { class: 'row' },
        h('div', { class: 'field' }, h('label', { for: 'llm-temp' }, 'Temperature'), temperature),
        h('div', { class: 'field' }, h('label', { for: 'llm-max' }, 'Max tokens'), maxTokens),
        h('div', { class: 'field' }, h('label', { for: 'llm-thinking' }, 'Thinking'), thinking)),
      thinkingHint,
      h('div', { class: 'row' }, send, h('span', { class: 'hint' }, 'Ctrl+Enter sends. Runs as you: it counts toward your LLM usage.'))));

  // ------------------------------------------------------------------ result
  const resultBox = h('div', { class: 'stack' }, h('div', { class: 'card' }, h('div', { class: 'card-body' },
    emptyState('Nothing sent yet', 'Write a prompt and press Send. The request, the raw reply and the timing show up here.', 'flask'))));
  const historyBox = h('div', { class: 'card hidden' });

  function section(title, text, { open = false, hint = '' } = {}) {
    const body = codeBlock(text, { max: 360 });
    const d = h('details', { class: 'llm-section' }, h('summary', {}, title, hint ? h('span', { class: 'faint' }, ` · ${hint}`) : null),
      h('div', { class: 'row' }, copyTextButton(() => text)), body);
    if (open) d.open = true;
    return d;
  }

  function show(r) {
    clear(resultBox);
    const chips = h('div', { class: 'row wrap' }, summaryChips(r).map((c) => h('span', { class: `chip ${c.kind}` }, c.label)));
    const parts = [h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Result'), chips))];
    const body = h('div', { class: 'card-body stack' });
    if (!r.ok) body.append(callout('danger', h('b', {}, 'The call failed. '), r.error || 'unknown error'));
    const hint = hintFor(r);
    if (hint) body.append(callout('info', hint));
    if (r.response) {
      body.append(h('div', { class: 'field' }, h('label', {}, 'Reply'), h('div', { class: 'stream-out' }, r.response.content || '(empty)')));
      const reasoning = reasoningOf(r);
      if (reasoning) body.append(section('Thinking (hidden reasoning)', reasoning, { hint: `${reasoning.length} characters` }));
    }
    if (r.wire?.request) body.append(section('Request sent to the model', pretty(r.wire.request), { open: true, hint: 'the exact body, no headers or keys' }));
    else body.append(section('Request (as the router built it)', pretty(r.request), { open: true, hint: 'this provider does not expose its wire body' }));
    if (r.wire?.response) body.append(section('Raw reply', pretty(r.wire.response), { hint: `HTTP ${r.wire.response.status ?? '?'}` }));
    if (r.wire?.request) body.append(section('Request as the router built it', pretty(r.request)));
    parts[0].append(body);
    resultBox.append(...parts);
  }

  function renderHistory() {
    historyBox.classList.toggle('hidden', !history.length);
    clear(historyBox);
    if (!history.length) return;
    historyBox.append(h('div', { class: 'card-head' }, h('h2', {}, 'This visit'), h('span', { class: 'sub' }, `${history.length} run${history.length === 1 ? '' : 's'}`)),
      h('div', { class: 'card-body stack' }, history.map((r) => h('button', { class: 'btn ghost llm-history-item', type: 'button', onclick: () => show(r) },
        h('span', { class: `chip ${r.ok ? 'completed' : 'failed'}` }, r.ok ? 'ok' : 'failed'), h('span', {}, historyLabel(r))))));
  }

  async function run() {
    const text = prompt.value.trim();
    if (!text) { toast('Write a prompt first.', 'error'); return; }
    await busy(send, async () => {
      clear(resultBox); resultBox.append(h('div', { class: 'card' }, h('div', { class: 'card-body' }, h('span', { class: 'faint' }, 'Waiting for the model…'))));
      const body = { role: role.value, prompt: text, temperature: Number(temperature.value), max_tokens: Number(maxTokens.value) };
      if (model.value.trim()) body.model = model.value.trim();
      if (system.value.trim()) body.system = system.value;
      if (!thinking.disabled && thinking.value) body.thinking = thinking.value === 'on';
      try {
        const r = await post('/admin/test/llm/run', body);
        if (!alive) return;
        history.unshift(r); if (history.length > 10) history.pop();
        show(r); renderHistory();
      } catch (e) {
        clear(resultBox); resultBox.append(h('div', { class: 'card' }, h('div', { class: 'card-body' }, callout('danger', h('b', {}, 'The request was refused. '), e.message || String(e)))));
      }
    });
  }
  prompt.addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); run(); } });

  page.append(pageHead('LLM test', 'Send one prompt through the real LLM router and see the request, the raw reply, the timing and the tokens. Nothing is saved except the usage count.'),
    h('div', { class: 'llmtest-layout' }, form, h('div', { class: 'stack' }, resultBox, historyBox)),
    h('div', { class: 'two-col' }, extra.cards));
  return { unmount() { alive = false; extra.ctl.abort(); } };
}
