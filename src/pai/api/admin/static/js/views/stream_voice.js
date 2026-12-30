// The two quick checks that sit under the LLM test form: token streaming and voice (TTS / STT). Each returns a card.
import { h, clear } from '../dom.js';
import { api, streamPost } from '../api.js';
import { btn, busy, toast, callout, statusChip } from '../ui.js';

/** `voice` is the answer of GET /admin/test/voice-status. `ctl.abort()` stops a stream that is still running. */
export function streamAndVoiceCards(voice) {
  const ctl = { abort() { llmCtl?.abort(); } };
  const llmPrompt = h('input', { class: 'input', id: 'llm-prompt', value: 'In one sentence, what is a DAG?', maxlength: 2000, 'aria-label': 'LLM test prompt' });
  const llmOut = h('div', { class: 'stream-out', 'aria-live': 'polite' });
  let llmCtl = null;
  const llmBtn = btn('Stream', { ic: 'bolt', variant: 'primary', onclick: async () => {
    if (llmCtl) { llmCtl.abort(); return; }
    llmCtl = new AbortController(); clear(llmOut); llmOut.classList.add('live'); llmBtn.querySelector('span').textContent = 'Stop';
    try {
      await streamPost('/admin/test/llm', { prompt: llmPrompt.value }, (ev) => {
        if (ev.event === 'delta') llmOut.append(document.createTextNode(ev.data.delta));
        if (ev.event === 'error') toast(ev.data.message || 'LLM error', 'error', { title: 'LLM test failed' });
      }, llmCtl.signal);
    } catch (e) { if (e.name !== 'AbortError') toast(e.message || String(e), 'error', { title: 'LLM test failed' }); }
    llmCtl = null; llmOut.classList.remove('live'); llmBtn.querySelector('span').textContent = 'Stream';
  } });
  const llmCard = h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'LLM streaming'), h('span', { class: 'sub' }, 'tokens arrive as they are generated')),
    h('div', { class: 'card-body stack' }, h('div', { class: 'row' }, llmPrompt, llmBtn), llmOut));

  const ttsText = h('input', { class: 'input', id: 'tts-text', value: 'Hello! The admin console is working.', maxlength: 1000, 'aria-label': 'Text to speak' });
  const audio = h('audio', { controls: true, class: 'hidden' });
  const ttsBtn = btn('Speak', { ic: 'speaker', variant: 'primary', disabled: !voice.available, onclick: () => busy(ttsBtn, async () => {
    try {
      const res = await api('POST', '/admin/test/tts', { body: { text: ttsText.value }, raw: true });
      const blob = await res.blob(); audio.src = URL.createObjectURL(blob); audio.classList.remove('hidden'); await audio.play().catch((e) => { if (e.name !== 'NotAllowedError') throw e; });  // not allowed = press play yourself
    } catch (e) { toast(e.message, 'error', { title: 'TTS failed' }); }
  }) });
  const file = h('input', { type: 'file', accept: '.wav,audio/wav', class: 'input', 'aria-label': 'Audio file to transcribe', disabled: !voice.available });
  const sttOut = h('div', { class: 'stream-out' }, h('span', { class: 'faint' }, 'Transcript appears here.'));
  const sttBtn = btn('Transcribe', { ic: 'mic', disabled: !voice.available, onclick: () => busy(sttBtn, async () => {
    if (!file.files[0]) { toast('Choose a .wav file first.', 'error'); return; }
    try {
      const r = await api('POST', '/admin/test/stt', { body: file.files[0], headers: { 'Content-Type': 'audio/wav' } });
      clear(sttOut); sttOut.append(h('div', {}, r.text || h('span', { class: 'faint' }, '(no speech recognised)')), h('div', { class: 'hint' }, `${r.provider} · ${r.audio_seconds}s of audio · ${r.elapsed_ms} ms`));
    } catch (e) { toast(e.message, 'error', { title: 'STT failed' }); }
  }) });
  const voiceCard = h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Voice'),
    h('div', { class: 'right' }, statusChip(voice.available ? 'completed' : 'failed'), h('span', { class: 'hint' }, voice.available ? `STT ${voice.stt} · TTS ${voice.tts}` : 'unavailable'))),
    h('div', { class: 'card-body stack' }, voice.available ? null : callout('warn', voice.reason || 'Voice is not configured.'),
      h('div', { class: 'row' }, ttsText, ttsBtn), audio, h('div', { class: 'row' }, file, sttBtn), sttOut));

  return { cards: [llmCard, voiceCard], ctl };
}
