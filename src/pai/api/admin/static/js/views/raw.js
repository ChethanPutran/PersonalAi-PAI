// Raw JSON — the aggregate payload exactly as the API returned it.
// Quiet look (board AdminRaw): line numbers (a CSS counter, so the text stays the JSON), coloured keys and values, and
// the size under the block.
import { h, clear } from '../dom.js';
import { btn, pageHead, copyTextButton } from '../ui.js';
import { isQuiet } from '../look.js';
import { jsonLineTokens, textStats } from '../quiet_views_model.js';

export async function mount(container, ctx) {
  const quiet = isQuiet();
  const pre = h('pre', { class: 'raw mono', id: 'raw-pre', tabindex: '0', 'aria-label': 'Raw admin data JSON' });
  const foot = quiet ? h('div', { class: 'q-raw-foot faint', id: 'raw-foot' }) : null;
  const text = () => (ctx.adminData.get().data ? JSON.stringify(ctx.adminData.get().data, null, 2) : '');
  container.append(h('div', { class: 'page q-obs q-raw' },
    pageHead('Raw JSON', 'GET /api/v1/system/admin/data — the single payload behind Overview, Devices, Plugins and Users.',
      copyTextButton(text), btn('Refresh', { ic: 'refresh', onclick: () => ctx.adminData.refresh() })),
    h('div', { class: 'card' }, pre), foot));
  const render = () => {
    const t = text();
    if (!quiet || !t) { pre.textContent = t || 'Loading…'; return; }
    clear(pre);
    pre.append(...t.split('\n').map((line) => h('span', { class: 'q-line' },
      ...jsonLineTokens(line).map((k) => (k.t === 'space' || k.t === 'text' ? k.v : h('span', { class: `q-j-${k.t}` }, k.v))), '\n')));
    foot.textContent = textStats(t);
  };
  render();
  const off = ctx.adminData.subscribe(render);
  return { unmount() { off(); } };
}
