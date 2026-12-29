// "Latency" of the Traces overview: one bar with the three parts of the wait; a click on a part (or its name) shows the
// steps inside it on their own time line. Numbers come from trace_latency_model.js. A step opens its span in the tree.
import { h } from '../dom.js';
import { fmtMs } from '../format.js';
import { reasoningText } from '../trace_tree.js';

let opened = { traceId: null, phase: null }; // the overview is drawn again while a request runs: keep the open part open

const percent = (share) => (share > 0 && share < 0.01 ? '<1%' : `${Math.round(share * 100)}%`);
const sized = (el, style) => { Object.assign(el.style, style); return el; };

/** What a model call spent its time on: "first token 0.57s · reasoning 6.07s, about 150 tokens · 535 tokens in, 170 out". */
function modelNote(m) {
  if (!m) return '';
  const tokens = m.promptTokens != null && m.completionTokens != null ? `${m.promptTokens} tokens in, ${m.completionTokens} out` : null;
  return [m.firstTokenMs == null ? null : `first token ${fmtMs(m.firstTokenMs)}`, reasoningText(m, fmtMs), tokens].filter(Boolean).join(' · ');
}

function stepRow(step, phase, onOpen) {
  const pct = (ms) => `${Math.min(100, (100 * ms) / phase.durationMs)}%`;
  const note = [modelNote(step.model), step.error ? 'failed' : ''].filter(Boolean).join(' · ');
  const bar = sized(h('span', { class: `lat-step-bar${step.wait ? ' lat-wait' : ''}` }), { left: pct(step.startMs), width: pct(step.durationMs) });
  // Lighter: the model had not answered with a single token yet (queued, or reading the prompt).
  if (step.model?.firstTokenMs != null) bar.append(sized(h('span', { class: 'lat-first-token' }), { width: `${Math.min(100, (100 * step.model.firstTokenMs) / step.durationMs)}%` }));
  const row = h('button', { type: 'button', class: `lat-step${step.depth ? ' lat-sub' : ''}`, title: `${step.label}: started after ${fmtMs(step.startMs)}, took ${fmtMs(step.durationMs)}${note ? ` (${note})` : ''}. Open in the span tree.` },
    h('span', { class: 'lat-step-name' }, step.label, note ? h('span', { class: `lat-note${step.error ? ' err-text' : ''}` }, note) : null),
    h('span', { class: 'lat-step-track' }, bar), h('span', { class: 'lat-step-ms' }, fmtMs(step.durationMs)));
  row.addEventListener('click', () => onOpen(step.nodeId));
  return row;
}

function detail(phase, onOpen) {
  if (!phase.durationMs) return h('div', { class: 'faint ov-none' }, 'This request had no such part.');
  const has = (test) => phase.steps.some(test);
  return h('div', { class: `lat-detail lat-${phase.id}` },
    h('div', { class: 'lat-axis' }, h('span', {}, phase.label), h('span', { class: 'lat-axis-ends' }, h('span', {}, '0'), h('span', {}, fmtMs(phase.durationMs))), h('span', {})),
    phase.steps.map((s) => stepRow(s, phase, onOpen)),
    phase.otherMs >= 1 ? h('div', { class: 'lat-other' }, h('span', {}, 'Small steps and time between steps'), h('span', {}), h('span', { class: 'lat-step-ms' }, fmtMs(phase.otherMs))) : null,
    has((s) => s.model?.firstTokenMs != null) || has((s) => s.wait) ? h('div', { class: 'lat-key' },
      has((s) => s.model?.firstTokenMs != null) ? h('span', {}, h('span', { class: 'lat-swatch lat-swatch-light' }), 'waiting for the first token') : null,
      has((s) => s.wait) ? h('span', {}, h('span', { class: 'lat-swatch lat-wait' }), 'waiting for you') : null) : null);
}

/** The chart. `onOpen(traceId, nodeId)` opens a span. */
export function latencySection(latency, traceId, onOpen) {
  const box = h('div', { class: 'lat-box' });
  const open = (nodeId) => onOpen(traceId, nodeId);
  const buttons = [];
  const show = (id) => {
    opened = { traceId, phase: id };
    for (const b of buttons) b.setAttribute('aria-expanded', String(b.dataset.phase === id));
    box.replaceChildren(...(id ? [detail(latency.phases.find((p) => p.id === id), open)] : []));
  };
  const button = (phase, cls, ...body) => {
    const b = h('button', { type: 'button', class: `${cls} lat-${phase.id}`, 'aria-expanded': 'false', dataset: { phase: phase.id }, title: `${phase.label}: ${fmtMs(phase.durationMs)} (${percent(phase.share)}). Click for the steps.` }, ...body);
    b.addEventListener('click', () => show(opened.traceId === traceId && opened.phase === phase.id ? null : phase.id));
    buttons.push(b);
    return b;
  };
  const bar = h('div', { class: 'lat-bar' }, latency.phases.filter((p) => p.durationMs > 0).map((p) => {
    const seg = sized(button(p, 'lat-seg'), { flexGrow: String(Math.max(p.share, 0.001)) });
    seg.tabIndex = -1; // the named buttons below do the same for the keyboard
    seg.setAttribute('aria-hidden', 'true');
    return seg;
  }));
  const parts = h('div', { class: 'lat-parts' }, latency.phases.map((p) => button(p, 'lat-part', h('span', { class: 'lat-swatch' }),
    h('span', { class: 'lat-part-name' }, p.label), h('b', {}, p.durationMs ? fmtMs(p.durationMs) : 'none'), h('span', { class: 'faint' }, percent(p.share)))));
  show(opened.traceId === traceId ? opened.phase : null);
  return h('div', { class: 'lat' },
    h('div', { class: 'faint lat-total' }, `${latency.running ? 'So far' : 'From the request to the answer'}: ${fmtMs(latency.totalMs)}. Click a part to see its steps.`),
    bar, parts, box,
    latency.after.map((a) => h('div', { class: 'faint lat-after' }, `After the answer (you did not wait for it): ${a.label.toLowerCase()}, ${fmtMs(a.durationMs)}`)));
}
