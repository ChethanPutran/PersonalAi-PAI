// Plugins — catalog with installs and per-device state, as the legacy page.
// Quiet look (PAI-FE-011 phase 8, boards AdminPlugins / AdminPluginDetail): each row has its plugin's tile and a chevron,
// the head carries the counts, a development server says what a click does, and outside development a click opens the
// plugin's own page (About, Users for a built-in, Devices) instead of the small dialog. The HUD is unchanged.
import { h, clear, patchInto } from '../dom.js';
import { icon } from '../icons.js';
import { api, get, post } from '../api.js';
import { btn, busy, statusChip, errorState, pageHead, modal, callout, toast } from '../ui.js';
import { openPluginLab } from '../plugin_lab.js';
import { isQuiet } from '../look.js';
import { pluginMark } from '../plugin_mark.js';
import { isBuiltin, versionLabel, platformsLabel, countsLine, userStates, enabledLine, policySwitches } from '../plugins_model.js';

export async function mount(container, ctx) {
  const quiet = isQuiet();
  const body = h('div', { class: 'card fit-card plugins-card' });
  const counts = h('span', { class: 'plugins-counts', id: 'plugins-counts' });
  const devNote = h('div', { class: 'plugins-dev-note' });
  const listPage = h('div', { class: 'page fit' }, quiet
    ? pageHead('Plugins', 'Catalog, installations and where each plugin is enabled.', counts)
    : pageHead('Plugins', 'Catalog, installations and where each plugin is enabled.', btn('Refresh', { ic: 'refresh', onclick: () => ctx.adminData.refresh() })),
  quiet ? devNote : null, body);
  const detail = h('div', { class: 'page plugin-detail', id: 'plugin-detail', hidden: true });
  container.append(listPage, detail);

  const devTools = () => !!ctx.store?.get?.().devTools;      // Plugin Lab (PAI-PLG-014): dev servers only
  let openId = null;                                          // the plugin whose page is open (quiet look, no dev tools)

  function showDetails(p) {
    if (devTools()) { openPluginLab(p.id, p.name); return; }
    if (quiet) { openPage(p.id); return; }
    const devs = p.devices || [];
    const list = devs.length
      ? h('ul', { class: 'plugin-devices' }, devs.map((d) => h('li', {}, h('code', {}, d.device_id), ` @ ${d.version ?? ''}`,
          d.is_installed ? statusChip('completed', 'installed') : statusChip('offline', 'not installed'),
          d.enabled_on_device ? statusChip('enabled') : null, d.last_error ? statusChip(d.last_error, 'error') : null)))
      : h('div', { class: 'empty-inline' }, 'Not installed on any device.');
    const policyHost = h('div', {});
    const drawPolicy = () => patchInto(policyHost, (n) => n.append(policyBlock(p, isBuiltin(p), drawPolicy)));
    drawPolicy();
    const m = modal({ title: p.name, body: h('div', {}, h('p', { class: 'sub-line' }, h('code', {}, p.id), ` · v${p.version || '?'}`), list, policyHost),
      actions: [btn('Close', { onclick: () => m.close() })] });
  }

  // ------------------------------------------------------------------ the plugin's page (quiet look)
  function setCrumb(id) {
    const t = document.getElementById('page-title'); if (!t) return;
    clear(t);
    if (!id) { t.textContent = 'Plugins'; return; }
    t.append(h('button', { class: 'crumb-link', type: 'button', id: 'plugin-crumb-back', onclick: () => closePage() }, 'Plugins'), icon('chevron', 'crumb-sep'), h('span', { class: 'crumb-here' }, id));
  }
  function openPage(id) { openId = id; listPage.hidden = true; detail.hidden = false; renderPage(ctx.adminData.get()); container.scrollTop = 0; }
  function closePage() { openId = null; detail.hidden = true; listPage.hidden = false; setCrumb(null); }

  // ------------------------------------------------------------------ admin policy (PAI-PLG-017)
  const policies = new Map();                                 // plugin id -> policy (null while loading)
  async function loadPolicy(id, onLoaded) {
    if (policies.has(id)) return;
    policies.set(id, null);
    try { policies.set(id, await get(`/system/plugins/${encodeURIComponent(id)}/policy`)); }
    catch (e) { policies.delete(id); toast(e.message, 'error'); return; }
    onLoaded();
  }
  async function setPolicy(input, id, key, value, onDone) {
    input.disabled = true;
    try { policies.set(id, await api('PUT', `/system/plugins/${encodeURIComponent(id)}/policy`, { body: { [key]: value } })); }
    catch (e) { input.checked = !value; toast(e.message, 'error'); }
    input.disabled = false;
    onDone();
  }
  /** The two switches ("Enabled for new users", "Ask before each use"); the same markup in both looks. */
  function policyBlock(p, builtin, rerender) {
    loadPolicy(p.id, rerender);
    return h('div', { class: 'plugin-policy', id: `plugin-policy-${p.id}` }, policySwitches(policies.get(p.id), policies.get(p.id)?.builtin ?? builtin).map((s) => {
      const inputId = `policy-${p.id}-${s.key}`;
      return h('div', { class: 'plugin-policy-row' },
        h('label', { class: 'plugin-policy-label', for: inputId }, s.label, h('span', { class: 'sub-line' }, s.hint)),
        h('label', { class: 'switch' }, h('input', { type: 'checkbox', role: 'switch', id: inputId, checked: s.checked, disabled: s.disabled,
          'aria-checked': String(s.checked), onchange: (e) => setPolicy(e.target, p.id, s.key, e.target.checked, rerender) }), h('span', { class: 'knob' })));
    }));
  }

  async function toggleUser(button, plugin, user, enabled) {
    await busy(button, async () => {
      try {
        await post(`/system/users/${encodeURIComponent(user.id)}/plugins/${encodeURIComponent(plugin.id)}/toggle`, { enabled });
        await ctx.adminData.refresh();
      } catch (e) { toast(e.message, 'error'); }
    });
  }

  function renderPage({ data }) {
    if (!openId) return;
    const p = (data?.plugins || []).find((x) => x.id === openId);
    setCrumb(openId);
    patchInto(detail, (root) => {
      if (!p) { root.append(h('div', { class: 'card' }, h('div', { class: 'card-body' }, callout('info', 'This plugin is not in the catalog any more.')))); return; }
      const builtin = isBuiltin(p);
      const states = builtin ? userStates(data.users, p.id) : [];
      const on = states.filter((x) => x.enabled).length;
      const devs = p.devices || [];
      const about = h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'About')),
        h('div', { class: 'card-body stack' }, p.description ? h('p', { class: 'plugin-about' }, p.description) : null,
          h('dl', { class: 'kv rows' },
            h('dt', {}, 'Name'), h('dd', {}, p.name || p.id),
            h('dt', {}, 'Version'), h('dd', {}, versionLabel(p)),
            h('dt', {}, 'Runs on'), h('dd', {}, platformsLabel(p) || '—'),
            h('dt', {}, 'Capabilities'), h('dd', {}, String((p.capabilities || []).length))),
          policyBlock(p, builtin, () => renderPage(ctx.adminData.get()))));
      const users = builtin ? h('div', { class: 'card plugin-users' },
        h('div', { class: 'card-head' }, h('h2', {}, 'Users'), h('span', { class: 'sub right' }, enabledLine(states))),
        states.length ? h('ul', { class: 'q-list' }, states.map((u) => h('li', {}, h('span', { class: 'q-list-main' }, u.email),
          statusChip(u.enabled ? 'completed' : 'pending', u.enabled ? 'enabled' : 'disabled'),
          btn(u.enabled ? 'Disable' : 'Enable', { size: 'sm', onclick: (e) => toggleUser(e.currentTarget, p, u, !u.enabled) }))))
          : h('div', { class: 'card-body' }, h('div', { class: 'empty-inline' }, 'No users yet.'))) : null;
      const devices = h('div', { class: 'card plugin-installs' },
        h('div', { class: 'card-head' }, h('h2', {}, 'Devices'), h('span', { class: 'sub right' }, builtin ? 'runs on the server' : `${p.installations ?? 0} installed · ${p.enabled_on_devices ?? 0} enabled`)),
        builtin ? h('div', { class: 'card-body' }, h('div', { class: 'empty-inline' }, 'Built-in: provided by the backend and switched per user; nothing is installed on a device.'))
          : devs.length ? h('ul', { class: 'q-list' }, devs.map((d) => h('li', {}, h('span', { class: 'q-list-main' }, h('code', {}, d.device_id), d.version ? h('span', { class: 'faint' }, ` v${d.version}`) : null),
            d.last_error ? statusChip('failed', 'error') : null,
            d.is_installed ? statusChip(d.enabled_on_device ? 'completed' : 'pending', d.enabled_on_device ? 'enabled' : 'installed') : statusChip('offline', 'not installed'))))
            : h('div', { class: 'card-body' }, h('div', { class: 'empty-inline' }, 'Not installed on any device.')));
      const state = builtin ? statusChip(on ? 'completed' : 'pending', on ? 'enabled' : 'off for everyone')
        : statusChip(devs.length ? 'completed' : 'pending', devs.length ? 'installed' : 'not installed');
      root.append(h('div', { class: 'plugin-title' }, pluginMark(p.id, 'sm'), h('code', { class: 'plugin-id' }, p.id), state),
        h('div', { class: 'plugin-grid' }, about, h('div', { class: 'stack' }, users, devices)));
    });
  }

  // ------------------------------------------------------------------ the list
  function render({ data, error }) {
    if (quiet) {
      counts.textContent = data ? countsLine(data.plugins) : '';
      patchInto(devNote, (n) => { if (devTools()) n.append(callout('info', h('b', {}, 'Development server. '), 'Click a plugin to open the Plugin Lab: its full manifest, a manual capability test and an LLM test. On other servers a click shows where it is installed.')); });
    }
    patchInto(body, (body) => {
      if (!data) { body.append(error ? errorState(error, () => ctx.adminData.refresh()) : h('div', { class: 'empty-inline', role: 'status' }, 'Loading…')); return; }
      const plugins = data.plugins || [];
      if (!plugins.length) { body.append(h('div', { class: 'empty-inline' }, 'No plugins in catalog.')); return; }
      const clickable = devTools() || quiet;
      body.append(h('div', { class: 'table-wrap fit-scroll' }, h('table', { class: 'data', id: 'plugins-table' },
        h('thead', {}, h('tr', {}, ['Plugin', 'Version', 'Platforms', 'Installs', 'Enabled', 'Details'].map((c) => h('th', { scope: 'col', class: c === 'Installs' || c === 'Enabled' ? 'num' : '' }, quiet && c === 'Details' ? h('span', { class: 'sr-only' }, c) : c)))),
        h('tbody', {}, plugins.map((p) => {
          const name = quiet
            ? h('td', {}, h('div', { class: 'plugin-cell' }, pluginMark(p.id, 'sm'), h('div', {}, h('strong', {}, p.name), h('span', { class: 'sub-line' }, h('code', {}, p.id)))))
            : h('td', {}, h('strong', {}, p.name), h('span', { class: 'sub-line' }, h('code', {}, p.id)));
          return h('tr', clickable ? { class: 'plab-row', tabindex: '0', title: devTools() ? 'Open the Plugin Lab' : `Open ${p.name}`, onclick: (e) => { if (!e.target.closest('button')) showDetails(p); }, onkeydown: (e) => { if (e.key === 'Enter') showDetails(p); } } : {}, name,
            h('td', {}, quiet ? versionLabel(p) : p.version || ''), h('td', {}, quiet ? platformsLabel(p) : (p.platforms || []).join(', ')), h('td', { class: 'num' }, String(p.installations ?? 0)),
            h('td', { class: 'num' }, String(p.enabled_on_devices ?? 0)), h('td', { class: quiet ? 'row-go' : '' }, btn('', { size: 'sm', ic: quiet ? 'chevron' : 'info', title: `Details for ${p.name}`, onclick: () => showDetails(p) })));
        })))));
    });
    renderPage({ data });
  }
  render(ctx.adminData.get());
  const off = ctx.adminData.subscribe(render);
  let lastDev = devTools();
  const offStore = ctx.store?.subscribe?.(() => { if (devTools() !== lastDev) { lastDev = devTools(); if (lastDev && openId) closePage(); render(ctx.adminData.get()); } });
  return { unmount() { off(); offStore?.(); } };
}
