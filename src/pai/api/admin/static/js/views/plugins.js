// Plugins — catalog with installs and per-device state, as the legacy page.
import { h, clear, patchInto } from '../dom.js';
import { btn, statusChip, errorState, pageHead, modal } from '../ui.js';
import { openPluginLab } from '../plugin_lab.js';

export async function mount(container, ctx) {
  const body = h('div', { class: 'card' });
  container.append(h('div', { class: 'page' }, pageHead('Plugins', 'Catalog, installations and where each plugin is enabled.', btn('Refresh', { ic: 'refresh', onclick: () => ctx.adminData.refresh() })), body));

  const devTools = () => !!ctx.store?.get?.().devTools;      // Plugin Lab (PAI-PLG-014): dev servers only

  function showDetails(p) {
    if (devTools()) { openPluginLab(p.id, p.name); return; }
    const devs = p.devices || [];
    const list = devs.length
      ? h('ul', { class: 'plugin-devices' }, devs.map((d) => h('li', {}, h('code', {}, d.device_id), ` @ ${d.version ?? ''}`,
          d.is_installed ? statusChip('completed', 'installed') : statusChip('offline', 'not installed'),
          d.enabled_on_device ? statusChip('enabled') : null, d.last_error ? statusChip(d.last_error, 'error') : null)))
      : h('div', { class: 'empty-inline' }, 'Not installed on any device.');
    const m = modal({ title: p.name, body: h('div', {}, h('p', { class: 'sub-line' }, h('code', {}, p.id), ` · v${p.version || '?'}`), list),
      actions: [btn('Close', { onclick: () => m.close() })] });
  }

  function render({ data, error }) {
    patchInto(body, (body) => {
      if (!data) { body.append(error ? errorState(error, () => ctx.adminData.refresh()) : h('div', { class: 'empty-inline', role: 'status' }, 'Loading…')); return; }
      const plugins = data.plugins || [];
      if (!plugins.length) { body.append(h('div', { class: 'empty-inline' }, 'No plugins in catalog.')); return; }
      body.append(h('div', { class: 'table-wrap' }, h('table', { class: 'data', id: 'plugins-table' },
        h('thead', {}, h('tr', {}, ['Plugin', 'Version', 'Platforms', 'Installs', 'Enabled', 'Details'].map((c) => h('th', { scope: 'col', class: c === 'Installs' || c === 'Enabled' ? 'num' : '' }, c)))),
        h('tbody', {}, plugins.map((p) => {
          const tr = h('tr', devTools() ? { class: 'plab-row', tabindex: '0', title: 'Open the Plugin Lab', onclick: (e) => { if (!e.target.closest('button')) showDetails(p); }, onkeydown: (e) => { if (e.key === 'Enter') showDetails(p); } } : {}, h('td', {}, h('strong', {}, p.name), h('span', { class: 'sub-line' }, h('code', {}, p.id))),
            h('td', {}, p.version || ''), h('td', {}, (p.platforms || []).join(', ')), h('td', { class: 'num' }, String(p.installations ?? 0)),
            h('td', { class: 'num' }, String(p.enabled_on_devices ?? 0)), h('td', {}, btn('', { size: 'sm', ic: 'info', title: `Details for ${p.name}`, onclick: () => showDetails(p) })));
          return tr;
        })))));
    });
  }
  render(ctx.adminData.get());
  const off = ctx.adminData.subscribe(render);
  let lastDev = devTools();
  const offStore = ctx.store?.subscribe?.(() => { if (devTools() !== lastDev) { lastDev = devTools(); render(ctx.adminData.get()); } });
  return { unmount() { off(); offStore?.(); } };
}
