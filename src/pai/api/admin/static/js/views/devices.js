// Devices — list from /system/admin/data; Disconnect (live devices) and Delete, exactly as the legacy page.
// Quiet look (PAI-FE-011, boards AdminDevices and AdminDeviceDetail): the list with the selected device in a column beside
// it (#/devices/<id> keeps the choice), and the device's own page with large charts (#/devices/<id>/page).
// HUD: a dialog, as before. In every look the open device's figures update live (PAI-DEV-021 live view, device_live.js).
import { h, clear, patchInto } from '../dom.js';
import { btn, statusChip, confirmDialog, errorState, pageHead, modal } from '../ui.js';
import { barChart, lineChart } from '../charts.js';
import { downsample, chartSpecs, fmtBytes, fmtRate, fmtPct } from '../device_resources.js';
import { kpis, recentRows, penaltyChips, sameKind, outcomeKind } from '../shadow_routing.js';
import { api } from '../api.js';
import { fmtDateTime, fmtTime, humanDuration, fmtAgo } from '../format.js';
import { icon } from '../icons.js';
import { isQuiet } from '../look.js';
import { deviceTile, switchChips, resourceBars } from '../admin_quiet_model.js';
import { pickDevice, figureRows, sparkSlots, sparkCaption, uptimeFigures, shortDuration, appendLivePoint, liveLabel, utcIso } from '../device_pane_model.js';
import { createLiveFeed } from '../device_live.js';

// The terminal opens in its own tab (its own page: xterm.js needs a slightly different CSP than the panel).
function openTerminal(d) {
  const url = `/admin/static/terminal.html?device=${encodeURIComponent(d.id)}&name=${encodeURIComponent(d.name || '')}`;
  window.open(url, `pai-terminal-${d.id}`, 'noopener');
}

const RANGES = [['1h', '1 hour'], ['24h', '24 hours'], ['7d', '7 days'], ['30d', '30 days'], ['90d', '90 days']];
const RES_RANGES = [['1h', '1 hour'], ['24h', '24 hours'], ['7d', '7 days'], ['10d', '10 days']];
const RANGE_SECONDS = { '1h': 3600, '24h': 86400, '7d': 7 * 86400, '10d': 10 * 86400 };
const REASONS = { connected: 'connected', disconnected: 'connection closed', heartbeat_timeout: 'no heartbeat', backend_restart: 'backend restarted', registered: 'registered' };
const ACTIVE_TASK = new Set(['created', 'initialized', 'queued', 'running', 'paused', 'pending', 'retrying']);
const enc = encodeURIComponent;

function kv(rows) {
  return h('dl', { class: isQuiet() ? 'kv rows' : 'kv' }, rows.filter((r) => r[1] !== null && r[1] !== undefined && r[1] !== '').flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, v)]));
}
/** The board's label / value rows inside a card (quiet look). */
function kvCard(rows) {
  return h('div', { class: 'dv-kv' }, rows.filter((r) => r[1] !== null && r[1] !== undefined && r[1] !== '')
    .map(([k, v]) => h('div', { class: 'dv-kv-row' }, h('span', { class: 'dv-kv-k' }, k), h('span', { class: 'dv-kv-v' }, v))));
}
const onOff = (b) => statusChip(b ? 'online' : 'offline', b ? 'on' : 'off');
const deviceStatus = (d) => statusChip(d.status === 'online' ? 'online' : (d.status || 'offline'));
const rangeSelect = (ranges, value, label, onchange) => h('select', { 'aria-label': label, onchange: (e) => onchange(e.target.value) },
  ranges.map(([v, l]) => h('option', { value: v, selected: v === value }, `Last ${l}`)));

/** Online/offline strip: one segment per interval, width = share of the window; grey = not recorded yet. */
function timeline(hist) {
  const t0 = Date.parse(hist.since), span = Date.parse(hist.until) - t0;
  const quiet = isQuiet();
  const strip = h('div', { class: 'presence-strip', role: 'img', 'aria-label': 'Online and offline periods' });
  if (!quiet) strip.style.cssText = 'display:flex;height:22px;border-radius:4px;overflow:hidden;background:var(--line);';
  let at = t0;
  const seg = (from, to, status) => {
    const el = h('div', { class: status === 'online' ? 'on' : status ? 'off' : 'none', title: status ? `${status}: ${fmtDateTime(new Date(from).toISOString())} – ${fmtDateTime(new Date(to).toISOString())} (${humanDuration((to - from) / 1000)})` : 'not recorded' });
    el.style.width = `${(100 * (to - from) / span).toFixed(3)}%`;
    if (!quiet) el.style.background = status === 'online' ? 'var(--ok, #2e9e5b)' : status ? 'var(--danger, #c0463c)' : 'transparent';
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

/** CPU / memory / disk / GPU / battery as labelled meters (quiet look). */
function bars(latest) {
  const rows = resourceBars(latest);
  if (!rows.length) return null;
  return h('div', { class: 'dv-bars' }, rows.map((r) => {
    const fill = h('div', { class: `dv-bar-fill ${r.tone}` }); fill.style.width = `${Math.max(0, Math.min(100, r.pct || 0))}%`;
    return h('div', { class: 'dv-bar' }, h('div', { class: 'dv-bar-head' }, h('strong', {}, r.label), h('span', {}, r.text)),
      h('div', { class: 'dv-bar-track', role: 'progressbar', 'aria-label': r.label, 'aria-valuemin': '0', 'aria-valuemax': '100', 'aria-valuenow': String(Math.round(r.pct || 0)) }, fill));
  }));
}

/** The board's small CPU bar chart: 24 slots across the chosen range, an empty slot drawn empty. */
function spark(points, since, until, range) {
  const slots = sparkSlots(points, { since, until });
  if (!slots.some((s) => s.value != null)) return null;
  const label = `CPU over the last ${RES_RANGES.find((r) => r[0] === range)?.[1] || range}`;
  return h('div', { class: 'dv-spark-wrap' },
    h('div', { class: 'dv-spark', role: 'img', 'aria-label': label }, slots.map((s) => {
      const b = h('div', { class: s.value == null ? 'dv-spark-bar empty' : 'dv-spark-bar', title: s.value == null ? `${fmtDateTime(s.start)}: no figures` : `${fmtDateTime(s.start)}: CPU ${fmtPct(s.value)}` });
      b.style.height = `${s.pct}%`;
      return b;
    })),
    h('div', { class: 'dv-spark-cap' }, h('span', {}, sparkCaption(range)), h('span', {}, 'now')));
}

/** Large line charts of the stored buckets (the device's own page and the HUD dialog). */
function charts(points) {
  const pts = downsample(points, 72);
  return chartSpecs(pts).map((spec) => {
    const sc = spec.scale || 1;
    return h('div', { class: 'dv-chart' }, h('h4', {}, spec.title), lineChart({
      labels: spec.points.map((q) => new Date(q.bucket_start).toLocaleString([], { hour12: false, month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })),
      titles: spec.points.map((q) => fmtDateTime(q.bucket_start)), ariaLabel: spec.title,
      series: spec.series.map((se, i) => ({ name: se.name, cls: `ch-s${i}`, values: spec.points.map((q) => (q[se.key] == null ? 0 : q[se.key] * sc)) })),
      fmt: (v) => `${Math.round(v * 10) / 10} ${spec.unit}` }));
  });
}

/** "Live · updated 12:04:31" / "Paused" beside the Resources heading. */
function liveBadge() {
  const el = h('span', { class: 'dv-live', role: 'status', 'aria-live': 'polite' });
  return { el, set(state, lastAt) { el.className = `dv-live ${state}`; el.textContent = liveLabel(state, lastAt, (t) => fmtTime(new Date(t).toISOString())); } };
}

/**
 * The Resources section of one device. `mode`: 'pane' (the column beside the list: meters, one line, small bars),
 * 'page' (the device's own page: meters and large charts) or 'hud' (the dialog, as before). Live figures arrive through
 * device_live.js; stop() must be called when the device is closed.
 */
function resourcesSection(d, ctx, mode) {
  let range = '24h', data = null, points = [], latest = null, feed = null, stopped = false;
  const box = h('div', { class: mode === 'hud' ? '' : 'card dv-res' });
  const badge = liveBadge();
  const sel = rangeSelect(RES_RANGES, range, 'Resources range', (v) => { range = v; load(); });
  const head = mode === 'hud' ? h('div', {}, h('h3', {}, 'Resources'), h('div', { class: 'row' }, sel, badge.el))
    : h('div', { class: 'dv-sec-head' }, h('h3', {}, 'Resources'), badge.el, sel);

  function span() {
    const until = Math.max(Date.parse(data.until), latest?.received_at ? Date.parse(latest.received_at) : 0);
    return { since: new Date(until - RANGE_SECONDS[range] * 1000).toISOString(), until: new Date(until).toISOString() };
  }
  function draw() {
    clear(box);
    const empty = (text) => h('p', { class: mode === 'hud' ? 'empty-inline' : 'dv-note-text' }, text);
    if (!data.sharing) {
      box.className = mode === 'hud' ? '' : 'card dv-res dv-note';
      box.append(empty('The owner turned off resource sharing for this device, so nothing is collected.'));
      return;
    }
    box.className = mode === 'hud' ? '' : `card dv-res${mode === 'page' ? ' dv-res-page' : ''}`;
    const l = latest, p = data.profile || {};
    const hardware = p.cpu_model || p.ram_total ? h('div', { class: 'faint dv-hw' }, `Hardware: ${[p.cpu_model, p.cores ? `${p.cores} cores` : null, p.ram_total ? `${fmtBytes(p.ram_total)} RAM` : null, p.os, p.has_battery ? 'battery' : null].filter(Boolean).join(' · ')}`) : null;
    const noHistory = () => empty(`No stored history for this period yet (kept ${data.retention_days} days, one point per ${Math.round((data.bucket_seconds || 300) / 60)} min).`);
    if (mode === 'hud') {
      const gpus = l ? l.gpus || [] : [];
      box.append(l ? kv([
        ['Reported', `${fmtDateTime(l.received_at)}${l.stale ? ' (stale: no recent heartbeat with figures)' : ''}`],
        ['CPU', `${fmtPct(l.cpu.percent)}${l.cpu.load1 != null ? ` · load ${Math.round(l.cpu.load1 * 100) / 100}` : ''}${l.cpu.cores ? ` · ${l.cpu.cores} cores` : ''}`],
        ['Memory', l.memory.total ? `${fmtPct(l.memory.used_pct)} of ${fmtBytes(l.memory.total)} (${fmtBytes(l.memory.available)} free)` : null],
        ['Disk', l.disk.total ? `${fmtPct(l.disk.used_pct)} of ${fmtBytes(l.disk.total)} (${fmtBytes(l.disk.free)} free)` : null],
        ...gpus.map((g, i) => [`GPU ${i + 1}`, `${g.name || 'GPU'} · ${fmtPct(g.util)} · ${fmtBytes(g.mem_used)} / ${fmtBytes(g.mem_total)}`]),
        ['Network', `${l.network.kind}${l.network.metered ? ' (metered)' : ''} · down ${fmtRate(l.network.rx_bps)} · up ${fmtRate(l.network.tx_bps)}${l.network.rtt_ms != null ? ` · ${Math.round(l.network.rtt_ms)} ms to PAI` : ''}`],
        ['Battery', l.battery ? `${fmtPct(l.battery.percent)}${l.battery.charging ? ' charging' : ''}${l.battery.power_save ? ' · power saver' : ''}` : null],
        ['Thermal', l.thermal],
        ['PAI itself', `CPU ${fmtPct(l.pai.cpu_percent)} · memory ${fmtBytes(l.pai.rss)}${l.pai.tasks_running != null ? ` · ${l.pai.tasks_running} task(s) running` : ''}`]])
        : empty('No figures received since the backend started.'));
      if (hardware) box.append(hardware);
      box.append(...(points.length ? charts(points) : [noHistory()]));
      return;
    }
    box.append(l ? bars(l) || empty('This device reports no CPU, memory or disk figures.') : empty('No figures received since the backend started.'));
    if (l) {
      // Element.append(null) would print "null" (tests/admin/js/no_null_append.test.mjs): leave absent parts out.
      box.append(...[kvCard(figureRows(l, { platform: d.platform || p.os || '', hasBattery: p.has_battery ?? null })),
        h('div', { class: 'dv-reported' }, l.stale ? `Reported ${fmtDateTime(l.received_at)} (stale: no recent heartbeat with figures)`
          : `Reported ${fmtAgo(l.received_at)} · ${fmtDateTime(l.received_at)}`)]);
    }
    if (mode === 'pane') {
      const w = span();
      box.append(spark(points, w.since, w.until, range) || noHistory());
      return;
    }
    if (hardware) box.append(hardware);
    box.append(points.length ? h('div', { class: 'dv-charts' }, charts(points)) : noHistory());
  }
  function onSample(l) {
    if (stopped || !data || !data.sharing) return;
    latest = l;
    points = appendLivePoint(points, l, data.bucket_seconds || 300);
    draw();
  }
  async function load() {
    clear(box); box.append(h('div', { class: 'empty-inline' }, 'Loading…'));
    try {
      const x = await api('GET', `/system/devices/${enc(d.id)}/resources?range=${range}`);
      if (stopped) return;
      data = x; points = x.points || []; latest = x.latest;
      draw();
      if (!x.sharing) { feed?.stop(); feed = null; badge.set('off', null); return; }
      if (!feed) {
        feed = createLiveFeed({ deviceId: d.id, bus: ctx.bus, onSample, onState: badge.set, initial: x.latest,
          poll: () => api('GET', `/system/devices/${enc(d.id)}/resources/latest`) });
      }
    } catch (e) { if (!stopped) { clear(box); box.append(errorState(e, load)); } }
  }
  return { head, box, load, stop() { stopped = true; feed?.stop(); feed = null; } };
}

/** The History section: figures and the online strip ('pane'), plus online time per bucket and the changes ('page', 'hud'). */
function historySection(d, mode) {
  let range = '24h', stopped = false;
  const box = h('div', { class: mode === 'hud' ? '' : 'card dv-hist' });
  const sel = rangeSelect(RANGES, range, 'History range', (v) => { range = v; load(); });
  const head = mode === 'hud' ? h('div', {}, h('h3', {}, 'History'), h('div', { class: 'row' }, sel)) : h('div', { class: 'dv-sec-head' }, h('h3', {}, 'History'), sel);
  async function load() {
    clear(box); box.append(h('div', { class: 'empty-inline' }, 'Loading…'));
    try {
      const x = await api('GET', `/system/devices/${enc(d.id)}/history?range=${range}`);
      if (stopped) return;
      const s = x.summary;
      clear(box);
      if (!x.intervals.length) { box.append(h('p', { class: mode === 'hud' ? 'empty-inline' : 'dv-note-text' }, 'No presence recorded for this period yet.')); return; }
      const hourly = x.bucket === 'hour';
      const perBucket = () => [h('h4', {}, hourly ? 'Online minutes per hour' : 'Online hours per day'),
        barChart({ labels: x.buckets.map((b) => (hourly ? new Date(b.start).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false }) : new Date(b.start).toLocaleDateString([], { month: 'short', day: 'numeric' }))),
          titles: x.buckets.map((b) => fmtDateTime(b.start)), ariaLabel: 'Online time per bucket',
          series: [{ name: 'Online', cls: 'ch-s0', values: x.buckets.map((b) => (hourly ? b.online_seconds / 60 : b.online_seconds / 3600)) }],
          fmt: (v) => `${Math.round(v * 10) / 10}${hourly ? ' min' : ' h'}` })];
      const changes = () => [h('h4', {}, 'Changes'),
        h('div', { class: 'table-wrap' }, h('table', { class: 'data' },
          h('thead', {}, h('tr', {}, ['When', 'Became', 'Why'].map((c) => h('th', { scope: 'col' }, c)))),
          h('tbody', {}, x.events.slice(0, 200).map((e) => h('tr', {}, h('td', {}, fmtDateTime(e.at)), h('td', {}, statusChip(e.status)), h('td', {}, REASONS[e.reason] || e.reason || '—'))))))];
      if (mode === 'hud') {
        box.append(
          kv([['Uptime', s.uptime_pct === null ? '—' : `${s.uptime_pct}%`], ['Online time', humanDuration(s.online_seconds)], ['Offline time', humanDuration(s.offline_seconds)],
            ['Connections', String(s.connections)], ['Disconnections', String(s.disconnections)],
            ['Longest online', humanDuration(s.longest_online_seconds)], ['Longest offline', humanDuration(s.longest_offline_seconds)]]),
          h('div', { class: 'faint' }, `${fmtDateTime(x.since)} → ${fmtDateTime(x.until)}  (green online, red offline, empty = not recorded)`),
          timeline(x), ...perBucket(), ...changes());
        return;
      }
      const figures = mode === 'page'
        ? [...uptimeFigures(s, shortDuration), ['Online time', shortDuration(s.online_seconds)], ['Disconnections', String(s.disconnections ?? 0)], ['Longest online', shortDuration(s.longest_online_seconds)]]
        : uptimeFigures(s, shortDuration);
      box.append(h('div', { class: 'dv-figs' }, figures.map(([k, v]) => h('div', { class: 'dv-fig' }, h('strong', {}, v), h('span', {}, k)))),
        timeline(x), h('div', { class: 'dv-legend' }, 'Green online, red offline, empty = not recorded'));
      if (mode === 'page') box.append(...perBucket(), ...changes());
    } catch (e) { if (!stopped) { clear(box); box.append(errorState(e, load)); } }
  }
  return { head, box, load, stop() { stopped = true; } };
}

const ownerLine = (x) => (x.owner ? `${x.owner.email || '—'}${x.owner.display_name ? ` (${x.owner.display_name})` : ''}` : '—');
const platformLine = (x) => [x.platform, x.platform_version].filter(Boolean).join(' ');
function switchesBlock(x) {
  return h('div', { class: 'dv-block' }, h('h3', {}, 'Owner switches'),
    h('div', { class: 'dv-switches' }, switchChips(x.switches).map((c) => h('span', { class: `dv-pill${c.on ? ' on' : ''}` }, c.label))),
    h('p', { class: 'dv-note-line' }, 'Only the owner changes these, on their own device.'));
}
function pluginsAndCaps(x) {
  return [h('h4', {}, `Plugins (${(x.plugins || []).length})`),
    (x.plugins || []).length ? h('div', {}, x.plugins.map((p) => h('span', { class: 'chip chip-gap' }, `${p.id} ${p.version}${p.installed ? '' : ' (not installed)'}${p.enabled ? '' : ' · disabled'}`))) : h('span', { class: 'faint' }, 'none'),
    h('h4', {}, `Capabilities (${(x.capabilities || []).length})`),
    (x.capabilities || []).length ? h('div', { class: 'faint' }, x.capabilities.join(', ')) : h('span', { class: 'faint' }, 'none reported')];
}

/** Details, resources and history of one device in a dialog (HUD look). Returns a closer. */
function openDialog(d, ctx) {
  const info = h('div', {}, h('div', { class: 'empty-inline' }, 'Loading…'));
  const res = resourcesSection(d, ctx, 'hud');
  const hist = historySection(d, 'hud');
  const m = modal({ title: `Device: ${d.name || d.id}`, wide: true, actions: [btn('Close', { onclick: () => m.close() })],
    body: h('div', {}, info, res.head, res.box, hist.head, hist.box), onClose: () => { res.stop(); hist.stop(); } });
  (async () => {
    try {
      const x = await api('GET', `/system/devices/${enc(d.id)}`);
      clear(info);
      info.append(
        kv([['Name', x.name], ['ID', h('code', {}, x.id)], ['Status', statusChip(x.status === 'online' ? 'online' : (x.status || 'offline'))],
          ['Connected now', x.connected ? 'yes' : 'no'], ['Last seen', fmtDateTime(utcIso(d.last_seen || x.last_seen))], ['Registered', fmtDateTime(utcIso(x.created_at))],
          ['Owner', ownerLine(x)], ['Owner ID', x.owner ? h('code', {}, x.owner.id) : null],
          ['Type', x.device_type], ['Platform', platformLine(x)], ['OS', x.os_version], ['Architecture', x.architecture],
          ['Hostname', x.hostname], ['App version', x.app_version], ['Runtime', x.runtime_version]]),
        h('h4', {}, 'Owner switches'),
        kv([['Remote install', onOff((x.switches || {}).remote_install)], ['Remote invoke', onOff((x.switches || {}).remote_invoke)],
          ['Log streaming', onOff((x.switches || {}).log_streaming)], ['Resource sharing', onOff((x.switches || {}).resource_reporting)], ['Terminal', onOff((x.switches || {}).terminal)]]),
        ...pluginsAndCaps(x));
    } catch (e) { clear(info); info.append(errorState(e, () => { m.close(); openDialog(d, ctx); })); }
  })();
  res.load(); hist.load();
  return () => m.close();
}

/** The selected device in the column beside the list (board AdminDevices). Returns a stopper. */
function fillPane(pane, d, ctx) {
  clear(pane);
  const info = h('div', { class: 'card dv-info' }, h('div', { class: 'empty-inline' }, 'Loading…'));
  const switches = h('div', {});
  const res = resourcesSection(d, ctx, 'pane');
  const hist = historySection(d, 'pane');
  pane.append(
    h('div', { class: 'dv-pane-head' }, tile(d, 'lg'), h('div', { class: 'dv-pane-title' }, h('h2', {}, d.name || d.id), h('code', { title: d.id }, d.id)), deviceStatus(d)),
    info, switches, h('div', { class: 'dv-block' }, res.head, res.box), h('div', { class: 'dv-block' }, hist.head, hist.box),
    h('button', { type: 'button', class: 'linkish dv-open-page', onclick: () => ctx.navigate(`devices/${enc(d.id)}/page`) }, 'Open the device page: large charts, plugins, running tasks', icon('chevron')));
  (async () => {
    try {
      const x = await api('GET', `/system/devices/${enc(d.id)}`);
      clear(info);
      info.append(kvCard([['ID', x.id], ['Connected now', x.connected ? 'yes' : 'no'], ['Last seen', fmtDateTime(utcIso(d.last_seen || x.last_seen))], ['Registered', fmtDateTime(utcIso(x.created_at))],
        ['Owner', ownerLine(x)], ['Type', x.device_type], ['Platform', platformLine(x)], ['OS', x.os_version],
        ['Hostname', x.hostname], ['App version', x.app_version], ['Runtime', x.runtime_version]]));
      switches.replaceWith(switchesBlock(x));
    } catch (e) { clear(info); info.append(errorState(e, () => fillPane(pane, d, ctx))); }
  })();
  res.load(); hist.load();
  return () => { res.stop(); hist.stop(); };
}

/** The device's own page (board AdminDeviceDetail), below it the large charts and the history. Returns a stopper. */
function fillPage(host, d, ctx, del) {
  clear(host);
  const about = h('section', { class: 'card dv-card', 'aria-label': 'About this device' }, h('div', { class: 'empty-inline' }, 'Loading…'));
  const runBody = h('div', { class: 'empty-inline' }, 'Loading…');
  const running = h('section', { class: 'card dv-card dv-running', 'aria-label': 'Running here' }, h('div', { class: 'dv-card-head' }, h('h3', {}, 'Running here')), runBody);
  const extra = h('div', { class: 'dv-page-extra' });
  const res = resourcesSection(d, ctx, 'page');
  const hist = historySection(d, 'page');
  host.append(h('div', { class: 'dv-page-top' }, about, running),
    h('section', { class: 'dv-block', 'aria-label': 'Resources' }, res.head, res.box),
    h('section', { class: 'dv-block', 'aria-label': 'History' }, hist.head, hist.box), extra);
  (async () => {
    try {
      const x = await api('GET', `/system/devices/${enc(d.id)}`);
      clear(about);
      const fig = (k, v) => h('div', { class: 'dv-about-fig' }, h('span', {}, k), h('strong', {}, v));
      about.append(h('div', { class: 'dv-card-head' }, h('h3', {}, 'About this device'), deviceStatus(x)),
        h('div', { class: 'dv-about' }, fig('Status', x.connected ? 'Connected' : x.status === 'online' ? 'Online' : 'Offline'), fig('Owner', ownerLine(x)),
          fig('System', [x.os_version || x.platform, x.architecture].filter(Boolean).join(' · ') || '—'), fig('Last seen', (d.last_seen || x.last_seen) ? fmtAgo(utcIso(d.last_seen || x.last_seen)) : '—')),
        h('div', { class: 'row dv-actions' },
          x.connected ? btn('Open terminal', { size: 'sm', ic: 'code', onclick: () => openTerminal(d) }) : null,
          btn('Delete device', { size: 'sm', variant: 'danger-text', ic: 'trash', onclick: () => del(d) })));
      extra.append(switchesBlock(x),
        h('section', { class: 'dv-block', 'aria-label': 'Details' }, h('h3', {}, 'Details, plugins and capabilities'),
          h('div', { class: 'card dv-plain' }, kvCard([['ID', x.id], ['Registered', fmtDateTime(utcIso(x.created_at))], ['Type', x.device_type], ['Platform', platformLine(x)],
            ['Hostname', x.hostname], ['App version', x.app_version], ['Runtime', x.runtime_version]]), ...pluginsAndCaps(x))));
    } catch (e) { clear(about); about.append(errorState(e, () => fillPage(host, d, ctx, del))); }
  })();
  (async () => {
    try {
      const t = await api('GET', '/system/tasks', { params: { limit: 200 } });
      const mine = (t.tasks || []).filter((x) => x.device_id === d.id && ACTIVE_TASK.has(String(x.status)));
      runBody.replaceWith(mine.length
        ? h('ul', { class: 'dv-run-list' }, mine.slice(0, 20).map((x) => h('li', {}, h('span', { class: 'dv-run-title' }, x.title || x.name || x.id),
          statusChip(x.status === 'pending' ? 'warn' : x.status, x.status === 'pending' ? 'waiting' : x.status))))
        : h('p', { class: 'dv-note-text' }, 'Nothing is running on this device.'));
    } catch (e) { runBody.replaceWith(errorState(e)); }
  })();
  res.load(); hist.load();
  return () => { res.stop(); hist.stop(); };
}

export async function mount(container, ctx) {
  const body = h('div', { class: 'card' });
  const routing = h('div', { class: 'card rs-card', id: 'routing-shadow' });
  const quiet = isQuiet();
  const linked = ctx.param ? decodeURIComponent(ctx.param) : null;
  const pageFor = quiet && ctx.params?.[1] === 'page' ? linked : null;
  // Quiet look: the list on the left, the selected device's details in a column beside it (board AdminDevices); HUD: a dialog.
  const pane = quiet ? h('aside', { class: 'dv-pane', id: 'device-pane', 'aria-label': 'Device details' },
    h('p', { class: 'dv-placeholder' }, 'Select a device to see its details, resources and history.')) : null;
  let selected = quiet && !pageFor ? linked : null;
  let stopOpen = null;                      // stops the open device's live figures (column, page or dialog)
  const closeOpen = () => { stopOpen?.(); stopOpen = null; };
  const head = pageHead('Devices', quiet ? 'Phones, desktops and servers registered with this backend. Select a device for its details, resources and history.'
    : 'Phones, desktops and servers registered with this backend.', btn('Refresh', { ic: 'refresh', onclick: () => { ctx.adminData.refresh(); loadRouting(); } }));

  async function act(fn, ok) {
    try { await fn(); ctx.toast(ok, 'success'); ctx.adminData.refresh(); return true; } catch (e) { ctx.toast(e.message, 'error'); return false; }
  }
  async function del(d) {
    if (await confirmDialog({ title: `Delete ${d.name}?`, message: 'The device is disconnected and removed. It cannot run tasks until it is paired again.', confirmLabel: 'Delete device', danger: true, ic: 'power' })) {
      if (await act(() => api('DELETE', `/system/devices/${d.id}`), 'Device deleted') && pageFor) ctx.navigate('devices');
    }
  }

  // ---------------------------------------------------------------- the device's own page (#/devices/<id>/page)
  if (pageFor) {
    const host = h('div', { class: 'page dv-detail' });
    container.append(host);
    const setCrumb = (name) => {
      const t = document.getElementById('page-title'); if (!t) return;
      clear(t);
      t.append(h('button', { class: 'crumb-link', type: 'button', id: 'device-crumb-back', onclick: () => ctx.navigate(`devices/${enc(pageFor)}`) }, 'Devices'),
        icon('chevron', 'crumb-sep'), h('span', { class: 'crumb-here' }, name));
    };
    let shown = false;
    const renderPage = ({ data, error }) => {
      if (shown) return;
      clear(host);
      if (!data) { host.append(error ? errorState(error, () => ctx.adminData.refresh()) : h('div', { class: 'empty-inline', role: 'status' }, 'Loading…')); return; }
      const d = (data.devices || []).find((x) => x.id === pageFor);
      if (!d) { host.append(h('div', { class: 'empty-inline' }, 'This device is not registered (any more).'), btn('All devices', { onclick: () => ctx.navigate('devices') })); return; }
      shown = true;
      setCrumb(d.name || d.id);
      stopOpen = fillPage(host, d, ctx, del);
    };
    renderPage(ctx.adminData.get());
    const offPage = ctx.adminData.subscribe(renderPage);
    return { unmount() { offPage(); closeOpen(); } };
  }

  container.append(quiet ? h('div', { class: 'page dv-page' }, h('div', { class: 'dv-split' }, h('div', { class: 'dv-main' }, head, routing, body), pane))
    : h('div', { class: 'page' }, head, routing, body));

  function select(d, { user = false } = {}) {
    if (!d || (selected === d.id && stopOpen)) return;
    selected = d.id;
    ctx.replace?.(`devices/${enc(d.id)}`);
    body.querySelectorAll('tr[data-device]').forEach((tr) => tr.classList.toggle('sel', tr.dataset.device === d.id));
    closeOpen();
    stopOpen = fillPane(pane, d, ctx);
    // Below 1100 px the column sits under the list: bring it into view when the user picked a device.
    if (user && window.matchMedia?.('(max-width: 1100px)').matches) pane.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
  function openHud(d) { closeOpen(); stopOpen = openDialog(d, ctx); }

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

  function render({ data, error }) {
    patchInto(body, (body) => {
      if (!data) { body.append(error ? errorState(error, () => ctx.adminData.refresh()) : h('div', { class: 'empty-inline', role: 'status' }, 'Loading…')); return; }
      const devices = data.devices || [];
      if (!devices.length) {
        body.append(h('div', { class: 'empty-inline' }, 'No devices registered yet.'));
        if (pane) { closeOpen(); selected = null; clear(pane); pane.append(h('p', { class: 'dv-placeholder' }, 'No device to show yet. Devices appear here once they sign in.')); }
        return;
      }
      if (quiet) { renderQuiet(body, devices); return; }
      body.append(h('div', { class: 'table-wrap' }, h('table', { class: 'data', id: 'devices-table' },
        h('thead', {}, h('tr', {}, ['Name', 'ID', 'Platform', 'Status', 'Connected', 'Last seen', 'Actions'].map((c) => h('th', { scope: 'col' }, c)))),
        h('tbody', {}, devices.map((d) => h('tr', {},
          h('td', {}, h('a', { href: '#', class: 'link', title: 'Details and history', onclick: (e) => { e.preventDefault(); openHud(d); } }, h('strong', {}, d.name)), d.hostname ? h('span', { class: 'sub-line' }, d.hostname) : null),
          h('td', {}, h('code', {}, d.id)),
          h('td', {}, `${d.platform || ''}/${d.architecture || ''}`),
          h('td', {}, deviceStatus(d)),
          h('td', {}, d.connected ? statusChip('online') : h('span', { class: 'faint' }, '—')),
          h('td', { title: d.last_seen || '' }, fmtDateTime(d.last_seen)),
          h('td', {}, h('div', { class: 'row-actions' },
            btn('Details', { size: 'sm', title: 'Details and history', onclick: () => openHud(d) }),
            d.connected ? btn('', { size: 'sm', ic: 'code', title: 'Open terminal', onclick: () => openTerminal(d) }) : null,
            d.connected ? btn('', { size: 'sm', variant: 'warn', ic: 'power', title: 'Disconnect device', onclick: () => act(() => api('POST', `/system/devices/${d.id}/disconnect`), 'Device disconnected') }) : null,
            btn('', { size: 'sm', variant: 'danger', ic: 'trash', title: 'Delete device', onclick: () => del(d) })))))))));
    });
  }
  function renderQuiet(body, devices) {
    body.append(h('div', { class: 'table-wrap' }, h('table', { class: 'data dv-table', id: 'devices-table' },
      h('thead', {}, h('tr', {}, ['Name', 'ID', 'Platform', 'Status', 'Last seen', 'Actions'].map((c) => h('th', { scope: 'col', class: c === 'Actions' ? 'right' : null }, c)))),
      h('tbody', {}, devices.map((d) => h('tr', { 'data-device': d.id, class: d.id === selected ? 'sel' : null, onclick: (e) => { if (!e.target.closest('button, a')) select(d, { user: true }); } },
        h('td', {}, h('div', { class: 'dv-name' }, tile(d), h('div', {}, h('a', { href: `#/devices/${enc(d.id)}`, class: 'link', onclick: (e) => { e.preventDefault(); select(d, { user: true }); } }, h('strong', {}, d.name)),
          d.hostname ? h('span', { class: 'sub-line' }, d.hostname) : null))),
        h('td', {}, h('code', { title: d.id }, d.id.length > 12 ? `${d.id.slice(0, 11)}…` : d.id)),
        h('td', {}, `${d.platform || ''}/${d.architecture || ''}`),
        h('td', {}, deviceStatus(d)),
        h('td', { title: d.last_seen || '' }, d.last_seen ? fmtAgo(d.last_seen) : '—'),
        h('td', { class: 'right' }, h('div', { class: 'row-actions' },
          btn('Details', { size: 'sm', title: 'Details and history', onclick: () => select(d, { user: true }) }),
          d.connected ? btn('', { size: 'sm', ic: 'code', title: 'Open terminal', onclick: () => openTerminal(d) }) : null,
          d.connected ? btn('', { size: 'sm', variant: 'warn', ic: 'power', title: 'Disconnect device', onclick: () => act(() => api('POST', `/system/devices/${d.id}/disconnect`), 'Device disconnected') }) : null,
          btn('', { size: 'sm', variant: 'danger', ic: 'trash', title: 'Delete device', onclick: () => del(d) })))))))));
    // The linked device, the one already open, else a connected one: the column is never left empty (board AdminDevices).
    const want = pickDevice(devices, { selected });
    if (want !== selected || !stopOpen) queueMicrotask(() => select(devices.find((x) => x.id === want)));   // after the morph
  }
  render(ctx.adminData.get());
  const off = ctx.adminData.subscribe(render);
  return { unmount() { off(); closeOpen(); } };
}
