// Devices — list from /system/admin/data; Disconnect (live devices) and Delete, exactly as the legacy page.
import { h, clear, patchInto } from '../dom.js';
import { btn, statusChip, confirmDialog, errorState, pageHead, modal } from '../ui.js';
import { barChart, lineChart } from '../charts.js';
import { downsample, chartSpecs, fmtBytes, fmtRate, fmtPct } from '../device_resources.js';
import { kpis, recentRows, penaltyChips, sameKind, outcomeKind } from '../shadow_routing.js';
import { api } from '../api.js';
import { fmtDateTime, humanDuration, fmtAgo } from '../format.js';
import { icon } from '../icons.js';
import { isQuiet } from '../look.js';
import { deviceTile, switchChips, resourceBars } from '../admin_quiet_model.js';

// The terminal opens in its own tab (its own page: xterm.js needs a slightly different CSP than the panel).
function openTerminal(d) {
  const url = `/admin/static/terminal.html?device=${encodeURIComponent(d.id)}&name=${encodeURIComponent(d.name || '')}`;
  window.open(url, `pai-terminal-${d.id}`, 'noopener');
}

const RANGES = [['1h', '1 hour'], ['24h', '24 hours'], ['7d', '7 days'], ['30d', '30 days'], ['90d', '90 days']];
const RES_RANGES = [['1h', '1 hour'], ['24h', '24 hours'], ['7d', '7 days'], ['10d', '10 days']];
const REASONS = { connected: 'connected', disconnected: 'connection closed', heartbeat_timeout: 'no heartbeat', backend_restart: 'backend restarted', registered: 'registered' };

function kv(rows) {
  return h('dl', { class: isQuiet() ? 'kv rows' : 'kv' }, rows.filter((r) => r[1] !== null && r[1] !== undefined && r[1] !== '').flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, v)]));
}
const onOff = (b) => statusChip(b ? 'online' : 'offline', b ? 'on' : 'off');

/** Online/offline strip: one segment per interval, width = share of the window; grey = not recorded yet. */
function timeline(hist) {
  const t0 = Date.parse(hist.since), span = Date.parse(hist.until) - t0;
  const strip = h('div', { class: 'presence-strip', role: 'img', 'aria-label': 'Online and offline periods' });
  strip.style.cssText = 'display:flex;height:22px;border-radius:4px;overflow:hidden;background:var(--line);';
  let at = t0;
  const seg = (from, to, status) => {
    const el = h('div', { title: status ? `${status}: ${fmtDateTime(new Date(from).toISOString())} – ${fmtDateTime(new Date(to).toISOString())} (${humanDuration((to - from) / 1000)})` : 'not recorded' });
    el.style.cssText = `width:${(100 * (to - from) / span).toFixed(3)}%;background:${status === 'online' ? 'var(--ok, #2e9e5b)' : status ? 'var(--danger, #c0463c)' : 'transparent'};`;
    strip.append(el);
  };
  for (const i of hist.intervals) {
    const a = Date.parse(i.start), b = Date.parse(i.end);
    if (a > at) seg(at, a, null);
    seg(a, b, i.status); at = b;
  }
  return strip;
}

/** The device's coloured tile (quiet look). */
function tile(d, size = 'sm') {
  const t = deviceTile(d.device_type);
  return h('span', { class: `q-mark ${size} tone-${t.tone}`, 'aria-hidden': 'true' }, icon(t.ic));
}

/** CPU / memory / disk as labelled bars (quiet look). */
function bars(latest) {
  const rows = resourceBars(latest);
  if (!rows.length) return null;
  return h('div', { class: 'dv-bars' }, rows.map((r) => {
    const fill = h('div', { class: `dv-bar-fill ${r.tone}` }); fill.style.width = `${Math.max(0, Math.min(100, r.pct || 0))}%`;
    return h('div', { class: 'dv-bar' }, h('div', { class: 'dv-bar-head' }, h('strong', {}, r.label), h('span', {}, r.text)),
      h('div', { class: 'dv-bar-track', role: 'progressbar', 'aria-label': r.label, 'aria-valuemin': '0', 'aria-valuemax': '100', 'aria-valuenow': String(Math.round(r.pct || 0)) }, fill));
  }));
}

/** Details, resources and history of one device: in a dialog (HUD), or into `host`, the pane beside the list (quiet). */
async function openDetail(d, ctx, host = null, actions = null) {
  const info = h('div', {}, h('div', { class: 'empty-inline' }, 'Loading…'));
  const histBox = h('div', {});
  let range = '24h';
  let resRange = '24h';
  const resBox = h('div', {});
  const resSel = h('select', { 'aria-label': 'Resources range', onchange: (e) => { resRange = e.target.value; loadResources(); } },
    RES_RANGES.map(([v, l]) => h('option', { value: v, selected: v === resRange }, `Last ${l}`)));
  const rangeSel = h('select', { 'aria-label': 'History range', onchange: (e) => { range = e.target.value; loadHistory(); } },
    RANGES.map(([v, l]) => h('option', { value: v, selected: v === range }, `Last ${l}`)));
  let m = null;
  if (host) {
    clear(host);
    host.append(h('div', { class: 'dv-pane-head' }, tile(d, ''), h('div', { class: 'dv-pane-title' }, h('h2', {}, d.name || d.id), h('code', { title: d.id }, d.id)),
      statusChip(d.status === 'online' ? 'online' : (d.status || 'offline'))),
    info, actions, h('div', { class: 'dv-sec-head' }, h('h3', {}, 'Resources'), resSel), resBox, h('div', { class: 'dv-sec-head' }, h('h3', {}, 'History'), rangeSel), histBox);
  } else {
    m = modal({ title: `Device: ${d.name || d.id}`, wide: true, actions: [btn('Close', { onclick: () => m.close() })],
      body: h('div', {}, info, h('h3', {}, 'Resources'), h('div', { class: 'row' }, resSel), resBox, h('h3', {}, 'History'), h('div', { class: 'row' }, rangeSel), histBox) });
  }

  async function loadResources() {
    clear(resBox); resBox.append(h('div', { class: 'empty-inline' }, 'Loading…'));
    try {
      const x = await api('GET', `/system/devices/${encodeURIComponent(d.id)}/resources?range=${resRange}`);
      clear(resBox);
      if (!x.sharing) { resBox.append(h('div', { class: 'empty-inline' }, 'The owner turned off resource sharing for this device, so nothing is collected.')); return; }
      const l = x.latest, p = x.profile || {};
      const gpus = l ? l.gpus || [] : [];
      if (host && bars(l)) resBox.append(bars(l));
      resBox.append(
        l ? kv([
          ['Reported', `${fmtDateTime(l.received_at)}${l.stale ? ' (stale: no recent heartbeat with figures)' : ''}`],
          ['CPU', host ? null : `${fmtPct(l.cpu.percent)}${l.cpu.load1 != null ? ` · load ${Math.round(l.cpu.load1 * 100) / 100}` : ''}${l.cpu.cores ? ` · ${l.cpu.cores} cores` : ''}`],
          ['Memory', !host && l.memory.total ? `${fmtPct(l.memory.used_pct)} of ${fmtBytes(l.memory.total)} (${fmtBytes(l.memory.available)} free)` : null],
          ['Disk', !host && l.disk.total ? `${fmtPct(l.disk.used_pct)} of ${fmtBytes(l.disk.total)} (${fmtBytes(l.disk.free)} free)` : null],
          ...gpus.map((g, i) => [`GPU ${i + 1}`, `${g.name || 'GPU'} · ${fmtPct(g.util)} · ${fmtBytes(g.mem_used)} / ${fmtBytes(g.mem_total)}`]),
          ['Network', `${l.network.kind}${l.network.metered ? ' (metered)' : ''} · down ${fmtRate(l.network.rx_bps)} · up ${fmtRate(l.network.tx_bps)}${l.network.rtt_ms != null ? ` · ${Math.round(l.network.rtt_ms)} ms to PAI` : ''}`],
          ['Battery', l.battery ? `${fmtPct(l.battery.percent)}${l.battery.charging ? ' charging' : ''}${l.battery.power_save ? ' · power saver' : ''}` : null],
          ['Thermal', l.thermal],
          ['PAI itself', `CPU ${fmtPct(l.pai.cpu_percent)} · memory ${fmtBytes(l.pai.rss)}${l.pai.tasks_running != null ? ` · ${l.pai.tasks_running} task(s) running` : ''}`]])
          : h('div', { class: 'empty-inline' }, 'No figures received since the backend started.'),
        p.cpu_model || p.ram_total ? h('div', { class: 'faint' }, `Hardware: ${[p.cpu_model, p.cores ? `${p.cores} cores` : null, p.ram_total ? `${fmtBytes(p.ram_total)} RAM` : null, p.os, p.has_battery ? 'battery' : null].filter(Boolean).join(' · ')}`) : null);
      const pts = downsample(x.points, 72);
      if (!pts.length) { resBox.append(h('div', { class: 'empty-inline' }, `No stored history for this period yet (kept ${x.retention_days} days, one point per ${Math.round((x.bucket_seconds || 300) / 60)} min).`)); return; }
      for (const spec of chartSpecs(pts)) {
        const sc = spec.scale || 1;
        resBox.append(h('h4', {}, spec.title), lineChart({
          labels: spec.points.map((q) => new Date(q.bucket_start).toLocaleString([], { hour12: false, month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })),
          titles: spec.points.map((q) => fmtDateTime(q.bucket_start)), ariaLabel: spec.title,
          series: spec.series.map((se, i) => ({ name: se.name, cls: `ch-s${i}`, values: spec.points.map((q) => (q[se.key] == null ? 0 : q[se.key] * sc)) })),
          fmt: (v) => `${Math.round(v * 10) / 10} ${spec.unit}` }));
      }
    } catch (e) { clear(resBox); resBox.append(errorState(e, loadResources)); }
  }

  async function loadHistory() {
    clear(histBox); histBox.append(h('div', { class: 'empty-inline' }, 'Loading…'));
    try {
      const x = await api('GET', `/system/devices/${encodeURIComponent(d.id)}/history?range=${range}`);
      const s = x.summary;
      clear(histBox);
      if (!x.intervals.length) { histBox.append(h('div', { class: 'empty-inline' }, 'No presence recorded for this period yet.')); return; }
      const hourly = x.bucket === 'hour';
      histBox.append(
        kv([['Uptime', s.uptime_pct === null ? '—' : `${s.uptime_pct}%`], ['Online time', humanDuration(s.online_seconds)], ['Offline time', humanDuration(s.offline_seconds)],
          ['Connections', String(s.connections)], ['Disconnections', String(s.disconnections)],
          ['Longest online', humanDuration(s.longest_online_seconds)], ['Longest offline', humanDuration(s.longest_offline_seconds)]]),
        h('div', { class: 'faint' }, `${fmtDateTime(x.since)} → ${fmtDateTime(x.until)}  (green online, red offline, empty = not recorded)`),
        timeline(x),
        h('h4', {}, hourly ? 'Online minutes per hour' : 'Online hours per day'),
        barChart({ labels: x.buckets.map((b) => (hourly ? new Date(b.start).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false }) : new Date(b.start).toLocaleDateString([], { month: 'short', day: 'numeric' }))),
          titles: x.buckets.map((b) => fmtDateTime(b.start)), ariaLabel: 'Online time per bucket',
          series: [{ name: 'Online', cls: 'ch-s0', values: x.buckets.map((b) => (hourly ? b.online_seconds / 60 : b.online_seconds / 3600)) }],
          fmt: (v) => `${Math.round(v * 10) / 10}${hourly ? ' min' : ' h'}` }),
        h('h4', {}, 'Changes'),
        h('div', { class: 'table-wrap' }, h('table', { class: 'data' },
          h('thead', {}, h('tr', {}, ['When', 'Became', 'Why'].map((c) => h('th', { scope: 'col' }, c)))),
          h('tbody', {}, x.events.slice(0, 200).map((e) => h('tr', {}, h('td', {}, fmtDateTime(e.at)), h('td', {}, statusChip(e.status)), h('td', {}, REASONS[e.reason] || e.reason || '—')))))));
    } catch (e) { clear(histBox); histBox.append(errorState(e, loadHistory)); }
  }

  try {
    const x = await api('GET', `/system/devices/${encodeURIComponent(d.id)}`);
    clear(info);
    info.append(
      kv([['Name', host ? null : x.name], ['ID', h('code', {}, x.id)], ['Status', host ? null : statusChip(x.status === 'online' ? 'online' : (x.status || 'offline'))],
        ['Connected now', x.connected ? 'yes' : 'no'], ['Last seen', fmtDateTime(x.last_seen)], ['Registered', fmtDateTime(x.created_at)],
        ['Owner', x.owner ? `${x.owner.email || '—'}${x.owner.display_name ? ` (${x.owner.display_name})` : ''}` : '—'], ['Owner ID', x.owner && !host ? h('code', {}, x.owner.id) : null],
        ['Type', x.device_type], ['Platform', [x.platform, x.platform_version].filter(Boolean).join(' ')], ['OS', x.os_version], ['Architecture', host ? null : x.architecture],
        ['Hostname', x.hostname], ['App version', x.app_version], ['Runtime', x.runtime_version]]),
      h('h4', {}, 'Owner switches'),
      host ? h('div', { class: 'dv-switches' }, switchChips(x.switches).map((c) => h('span', { class: `chip ${c.on ? 'online' : 'offline'}` }, c.label)),
        h('p', { class: 'faint' }, 'Only the owner changes these, on their own device.')) : kv([['Remote install', onOff((x.switches || {}).remote_install)], ['Remote invoke', onOff((x.switches || {}).remote_invoke)],
        ['Log streaming', onOff((x.switches || {}).log_streaming)], ['Resource sharing', onOff((x.switches || {}).resource_reporting)], ['Terminal', onOff((x.switches || {}).terminal)]]),
      h('h4', {}, `Plugins (${(x.plugins || []).length})`),
      (x.plugins || []).length ? h('div', {}, x.plugins.map((p) => h('span', { class: 'chip chip-gap' }, `${p.id} ${p.version}${p.installed ? '' : ' (not installed)'}${p.enabled ? '' : ' · disabled'}`))) : h('span', { class: 'faint' }, 'none'),
      h('h4', {}, `Capabilities (${(x.capabilities || []).length})`),
      (x.capabilities || []).length ? h('div', { class: 'faint' }, x.capabilities.join(', ')) : h('span', { class: 'faint' }, 'none reported'));
  } catch (e) { clear(info); info.append(errorState(e, () => { m?.close(); openDetail(d, ctx, host, actions); })); }
  loadResources();
  loadHistory();
}

export async function mount(container, ctx) {
  const body = h('div', { class: 'card' });
  const routing = h('div', { class: 'card rs-card', id: 'routing-shadow' });
  const quiet = isQuiet();
  // Quiet look: the list on the left, the selected device's details beside it (board AdminDevices); HUD: a dialog.
  const pane = quiet ? h('aside', { class: 'card dv-pane', id: 'device-pane', 'aria-label': 'Selected device' }) : null;
  let selected = null;
  const head = pageHead('Devices', quiet ? 'Phones, desktops and servers registered with this backend. Select a device for its details, resources and history.'
    : 'Phones, desktops and servers registered with this backend.', btn('Refresh', { ic: 'refresh', onclick: () => { ctx.adminData.refresh(); loadRouting(); } }));
  container.append(quiet ? h('div', { class: 'page dv-page' }, head, h('div', { class: 'dv-split' }, h('div', { class: 'dv-main' }, routing, body), pane))
    : h('div', { class: 'page' }, head, routing, body));
  function select(d) {
    selected = d.id;
    body.querySelectorAll('tr[data-device]').forEach((tr) => tr.classList.toggle('sel', tr.dataset.device === d.id));
    openDetail(d, ctx, pane, h('div', { class: 'row dv-actions' },      // board AdminDeviceDetail: the actions under "About this device"
      d.connected ? btn('Open terminal', { size: 'sm', ic: 'code', onclick: () => openTerminal(d) }) : null,
      btn('Delete device', { size: 'sm', variant: 'danger-text', ic: 'trash', onclick: () => del(d) })));
  }

  // Shadow-mode resource scorer (design_docs/01_orchestration/resource_aware_routing.md): what the reported resources
  // would have picked, next to what the router picked. Read only; routing is never changed by it.
  async function loadRouting() {
    clear(routing);
    routing.append(h('div', { class: 'empty-inline', role: 'status' }, 'Loading routing…'));
    try {
      const x = await api('GET', '/system/routing/shadow');
      const devices = (ctx.adminData.get().data || {}).devices || [];
      clear(routing);
      const shadow = x.mode === 'shadow';
      routing.append(h('div', { class: 'rs-head' },
        h('div', {}, h('h3', {}, 'Routing: resource scorer'),
          h('p', { class: 'rs-sub' }, shadow
            ? 'Records which device the reported CPU, memory, battery and network figures would pick, beside the device the router picked. It never changes routing.'
            : 'Off. Set orchestration.resource_routing to "shadow" and restart to start recording.')),
        statusChip(shadow ? 'running' : 'offline', shadow ? 'shadow mode' : 'off')));
      if (!shadow) return;
      routing.append(h('div', { class: 'rs-kpis' }, kpis(x).map((k) => h('div', { class: `rs-kpi${k.tone ? ` ${k.tone}` : ''}`, title: k.hint },
        h('div', { class: 'rs-kpi-value' }, k.value), h('div', { class: 'rs-kpi-label' }, k.label)))));
      const pens = penaltyChips(x);
      routing.append(h('div', { class: 'rs-pen' }, h('span', { class: 'rs-pen-label' }, "Penalties on the router's picks"),
        pens.length ? pens.map((p) => h('span', { class: 'rs-pen-chip' }, p.label, h('b', {}, `×${p.count}`))) : h('span', { class: 'faint' }, 'none'),
        h('span', { class: 'faint rs-pen-note' }, 'Counts reset when the backend restarts.')));
      const rows = recentRows(x, devices);
      if (!rows.length) { routing.append(h('div', { class: 'empty-inline' }, 'No decision with a real choice between devices yet.')); return; }
      routing.append(h('h4', { class: 'rs-table-title' }, 'Recent decisions'),
        h('div', { class: 'table-wrap rs-table' }, h('table', { class: 'data' },
        h('thead', {}, h('tr', {}, ['When', 'Capability', 'Router picked', 'Scorer would pick', 'Same?', 'Outcome', 'Router penalties'].map((c) => h('th', { scope: 'col' }, c)))),
        h('tbody', {}, rows.map((r) => h('tr', { class: r.stressed ? 'rs-stressed' : null },
          h('td', { title: r.at || '' }, fmtDateTime(r.at)), h('td', {}, h('code', {}, r.capability)), h('td', {}, r.router),
          h('td', { class: r.agrees ? null : 'rs-differs' }, r.scorer),
          h('td', {}, statusChip(sameKind(r), r.agrees ? 'same' : (r.stressed ? 'differs (stressed)' : 'differs'))),
          h('td', {}, r.outcome === '—' ? h('span', { class: 'faint' }, '—') : statusChip(outcomeKind(r.outcome), r.outcome)),
          h('td', { class: 'rs-pens' }, r.penalties.length ? r.penalties.map((p) => h('span', { class: 'rs-pen-chip' }, p.replace(/_/g, ' '))) : h('span', { class: 'faint' }, '—'))))))));
    } catch (e) { clear(routing); routing.append(errorState(e, loadRouting)); }
  }
  loadRouting();

  async function act(fn, ok) {
    try { await fn(); ctx.toast(ok, 'success'); ctx.adminData.refresh(); } catch (e) { ctx.toast(e.message, 'error'); }
  }
  async function del(d) {
    if (await confirmDialog({ title: `Delete ${d.name}?`, message: 'The device is disconnected and removed. It cannot run tasks until it is paired again.', confirmLabel: 'Delete device', danger: true, ic: 'power' }))
      act(() => api('DELETE', `/system/devices/${d.id}`), 'Device deleted');
  }
  function render({ data, error }) {
    patchInto(body, (body) => {
      if (!data) { body.append(error ? errorState(error, () => ctx.adminData.refresh()) : h('div', { class: 'empty-inline', role: 'status' }, 'Loading…')); return; }
      const devices = data.devices || [];
      if (!devices.length) { body.append(h('div', { class: 'empty-inline' }, 'No devices registered yet.')); if (pane) { clear(pane); pane.append(h('div', { class: 'empty-inline' }, 'Nothing to show.')); } return; }
      if (quiet) { renderQuiet(body, devices); return; }
      body.append(h('div', { class: 'table-wrap' }, h('table', { class: 'data', id: 'devices-table' },
        h('thead', {}, h('tr', {}, ['Name', 'ID', 'Platform', 'Status', 'Connected', 'Last seen', 'Actions'].map((c) => h('th', { scope: 'col' }, c)))),
        h('tbody', {}, devices.map((d) => h('tr', {},
          h('td', {}, h('a', { href: '#', class: 'link', title: 'Details and history', onclick: (e) => { e.preventDefault(); openDetail(d, ctx); } }, h('strong', {}, d.name)), d.hostname ? h('span', { class: 'sub-line' }, d.hostname) : null),
          h('td', {}, h('code', {}, d.id)),
          h('td', {}, `${d.platform || ''}/${d.architecture || ''}`),
          h('td', {}, statusChip(d.status === 'online' ? 'online' : (d.status || 'offline'))),
          h('td', {}, d.connected ? statusChip('online') : h('span', { class: 'faint' }, '—')),
          h('td', { title: d.last_seen || '' }, fmtDateTime(d.last_seen)),
          h('td', {}, h('div', { class: 'row-actions' },
            btn('Details', { size: 'sm', title: 'Details and history', onclick: () => openDetail(d, ctx) }),
            d.connected ? btn('', { size: 'sm', ic: 'code', title: 'Open terminal', onclick: () => openTerminal(d) }) : null,
            d.connected ? btn('', { size: 'sm', variant: 'warn', ic: 'power', title: 'Disconnect device', onclick: () => act(() => api('POST', `/system/devices/${d.id}/disconnect`), 'Device disconnected') }) : null,
            btn('', { size: 'sm', variant: 'danger', ic: 'trash', title: 'Delete device', onclick: () => del(d) })))))))));
    });
  }
  function renderQuiet(body, devices) {
    body.append(h('div', { class: 'table-wrap' }, h('table', { class: 'data dv-table', id: 'devices-table' },
      h('thead', {}, h('tr', {}, ['Name', 'ID', 'Platform', 'Status', 'Last seen', 'Actions'].map((c) => h('th', { scope: 'col', class: c === 'Actions' ? 'right' : null }, c)))),
      h('tbody', {}, devices.map((d) => h('tr', { 'data-device': d.id, class: d.id === selected ? 'sel' : null, onclick: (e) => { if (!e.target.closest('button, a')) select(d); } },
        h('td', {}, h('div', { class: 'dv-name' }, tile(d), h('div', {}, h('a', { href: '#', class: 'link', onclick: (e) => { e.preventDefault(); select(d); } }, h('strong', {}, d.name)),
          d.hostname ? h('span', { class: 'sub-line' }, d.hostname) : null))),
        h('td', {}, h('code', {}, d.id.length > 12 ? `${d.id.slice(0, 11)}…` : d.id)),
        h('td', {}, `${d.platform || ''}/${d.architecture || ''}`),
        h('td', {}, statusChip(d.status === 'online' ? 'online' : (d.status || 'offline'))),
        h('td', { title: d.last_seen || '' }, d.last_seen ? fmtAgo(d.last_seen) : '—'),
        h('td', { class: 'right' }, h('div', { class: 'row-actions' },
          btn('Details', { size: 'sm', title: 'Details and history', onclick: () => select(d) }),
          d.connected ? btn('', { size: 'sm', ic: 'code', title: 'Open terminal', onclick: () => openTerminal(d) }) : null,
          d.connected ? btn('', { size: 'sm', variant: 'warn', ic: 'power', title: 'Disconnect device', onclick: () => act(() => api('POST', `/system/devices/${d.id}/disconnect`), 'Device disconnected') }) : null,
          btn('', { size: 'sm', variant: 'danger', ic: 'trash', title: 'Delete device', onclick: () => del(d) })))))))));
    const cur = devices.find((d) => d.id === selected);
    if (!cur) queueMicrotask(() => select(devices[0]));      // first load, or the selected device was deleted (after the morph)
  }
  render(ctx.adminData.get());
  const off = ctx.adminData.subscribe(render);
  return { unmount() { off(); } };
}
