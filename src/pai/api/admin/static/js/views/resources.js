import { h, s, clear, morph } from '../dom.js';
import { icon } from '../icons.js';
import { get, post } from '../api.js';
import { sparkline, skeletonRows, errorState, pageHead, btn, modal, confirmDialog, toast } from '../ui.js';
import { fmtDuration, fmtNumber } from '../format.js';
import { resourceGroups, fmtBytes } from '../resources_model.js';
import { every } from '../poll.js';
import { providerRows, modeText } from '../providers_model.js';
import { isQuiet } from '../look.js';
import { normalizedLineChart } from '../charts.js';

const MAX_POINTS = 60;
const STATUS_ORDER = ['running', 'queued', 'initialized', 'created', 'pending', 'paused', 'retrying', 'completed', 'failed', 'cancelled'];
const STATUS_COLOR = { running: 'var(--running)', queued: 'var(--info)', initialized: 'var(--info)', created: 'var(--pending)', pending: 'var(--pending)',
  paused: 'var(--warn)', retrying: 'var(--info)', completed: 'var(--ok)', failed: 'var(--danger)', cancelled: 'var(--cancelled)' };

function statCard(label, ic, value, unit, spark, foot) {
  return h('div', { class: 'card stat' },
    h('div', { class: 'stat-label' }, icon(ic), label),
    h('div', { class: 'stat-value' }, value, unit ? h('small', {}, unit) : null),
    h('div', { class: 'stat-foot' }, h('span', {}, foot || ''), spark || null));
}

function lineChart(series, { width = 640, height = 160, pad = 28 } = {}) {
  const svg = s('svg', { class: 'chart', viewBox: `0 0 ${width} ${height}`, preserveAspectRatio: 'none', role: 'img', 'aria-label': 'Resource usage over time' });
  const longest = Math.max(...series.map((x) => x.values.length), 0);
  for (let i = 0; i <= 3; i++) {
    const y = pad / 2 + i * ((height - pad) / 3);
    svg.append(s('line', { class: 'grid-line', x1: 0, x2: width, y1: y, y2: y }));
  }
  if (longest < 2) return svg;
  series.forEach((ser, idx) => {
    const vals = ser.values; const min = Math.min(...vals), max = Math.max(...vals); const span = max - min || 1;
    const pts = vals.map((v, i) => [(i / (MAX_POINTS - 1)) * width, height - pad / 2 - ((v - min) / span) * (height - pad)]);
    const off = width - (vals.length - 1) / (MAX_POINTS - 1) * width;
    const d = pts.map(([x, y], i) => `${i ? 'L' : 'M'}${(x + off - (pts[0][0])).toFixed(1)},${y.toFixed(1)}`).join(' ');
    if (idx === 0) svg.append(s('path', { class: 'a1', d: `${d} L${width},${height} L${off.toFixed(1)},${height} Z` }));
    svg.append(s('path', { class: idx === 0 ? 'l1' : 'l2', d }));
    svg.append(s('text', { class: 'axis', x: 4, y: idx === 0 ? 11 : height - 4 }, `${ser.label}: ${max.toFixed(ser.digits ?? 0)} max`));
  });
  return svg;
}

export async function mount(container, ctx) {
  const hist = { rss: [], tasks: [], active: [], cpu: [] };
  let sys = null; let db = null; let voice = null; let providers = null;
  const page = h('div', { class: 'page resources-page' });
  container.append(page);
  let timer = null; let alive = true;

  const header = pageHead('Resources', 'Live health of the runtime: tasks, DAGs, devices, voice and process resources.',
    btn('Refresh', { ic: 'refresh', onclick: () => load(true) }));
  const body = h('div', { class: 'stack' }, h('div', { class: 'grid stats' }, [1, 2, 3, 4, 5].map(() => h('div', { class: 'card stat' }, h('div', { class: 'skeleton skel-stat' })))),
    h('div', { class: 'card' }, skeletonRows(4, 4)));
  page.append(header, body);

  async function load(force = false) {
    try {
      const [o, sy, dbh, vo, pv] = await Promise.all([get('/admin/overview'), get('/admin/system').catch(() => null), get('/admin/database').catch(() => null), get('/admin/voice').catch(() => null), get('/admin/providers').catch(() => null)]);
      if (!alive) return;
      sys = sy; db = dbh; voice = vo; providers = pv;
      withRemoteLlm(sy);
      if (sy?.cpu?.percent != null) { hist.cpu.push(sy.cpu.percent); if (hist.cpu.length > MAX_POINTS) hist.cpu.shift(); }
      const push = (arr, v) => { arr.push(v); if (arr.length > MAX_POINTS) arr.shift(); };
      push(hist.rss, o.process.rss_mb); push(hist.tasks, o.process.asyncio_tasks); push(hist.active, o.active_tasks);
      render(o);
    } catch (e) {
      if (!alive) return;
      clear(body); body.append(h('div', { class: 'card' }, errorState(e, () => load(true))));
      if (force) console.error('[admin] overview', e);
    }
  }

  const meter = (pct) => { const m = h('div', { class: `meter${pct >= 90 ? ' hot' : ''}`, role: 'progressbar', 'aria-valuenow': String(Math.round(pct)) }, h('i', {})); m.firstChild.style.width = `${Math.max(0, Math.min(100, pct))}%`; return m; };
  const pctText = (v) => (v == null ? '—' : `${Number(v).toFixed(0)}`);

  /** The LLM server may run in another container: then the process scan cannot see it, but its own /metrics gives CPU and memory. */
  function withRemoteLlm(sy) {
    const srv = sy?.llm_server?.server;
    if (!srv || (sy.components || []).some((c) => c.name === 'LLM server')) return;
    const mine = sy.llm_server.gpus || [];                                            // GPUs the operator says belong to the server
    const own = mine.length ? mine.reduce((a, g) => a + (g.memory_used_mb || 0), 0) : null;
    sy.components = [...(sy.components || []), { name: 'LLM server', processes: 1, threads: null, cpu_percent: srv.cpu_percent ?? 0, rss_mb: srv.rss_mb,
      gpu_memory_mb: own, source: 'metrics', details: [] }];
  }

  function systemCards() {
    if (!sys) return [];
    const cards = [];
    const cpu = sys.cpu || {};
    cards.push(statCard('CPU (host)', 'cpu', pctText(cpu.percent), '%', sparkline(hist.cpu), `${cpu.cores ?? '?'} cores${cpu.load ? ` · load ${cpu.load[0]}` : ''}`));
    const mem = sys.memory || {};
    if (mem.total_mb) cards.push(statCard('Memory (host)', 'cpu', fmtBytes(mem.used_mb * 1048576), '', null, `of ${fmtBytes(mem.total_mb * 1048576)}`));
    const gpus = sys.gpus || [];
    if (gpus.length) {
      const busiest = Math.max(...gpus.map((g) => g.utilization_percent ?? 0));
      cards.push(statCard('GPU (busiest)', 'bolt', pctText(busiest), '%', null, `${gpus.length} GPU${gpus.length > 1 ? 's' : ''}`));
    }
    const l = sys.llm_server;
    if (l) {
      const m = l.metrics || {};
      cards.push(statCard('LLM server', 'chat', l.reachable ? (m.requests_running ?? 0).toString() : 'down', l.reachable ? 'running' : '',
        null, l.reachable ? `${m.requests_waiting ?? 0} waiting${m.kv_cache_percent != null ? ` · KV cache ${m.kv_cache_percent.toFixed(0)}%` : ''}` : 'no answer on /metrics'));
    }
    return cards;
  }

  function gpuCard() {
    const gpus = sys?.gpus || [];
    if (!gpus.length) return null;
    return h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'GPUs'), h('span', { class: 'sub' }, 'whole machine, all processes')),
      h('div', { class: 'card-body' }, gpus.map((g) => {
        const memPct = g.memory_total_mb ? (100 * g.memory_used_mb) / g.memory_total_mb : 0;
        return h('div', { class: 'gpu-row' },
          h('div', { class: 'gpu-head' }, h('b', {}, `GPU ${g.index} · ${g.name}`), h('span', {}, `${pctText(g.utilization_percent)}% busy`)),
          meter(g.utilization_percent ?? 0),
          h('div', { class: 'gpu-head' }, h('span', { class: 'faint' }, 'Memory'), h('span', {}, `${fmtBytes(g.memory_used_mb * 1048576)} / ${fmtBytes(g.memory_total_mb * 1048576)}`)),
          meter(memPct),
          h('div', { class: 'gpu-meta' }, g.temperature_c != null ? h('span', {}, `${g.temperature_c} °C`) : null,
            g.power_w != null ? h('span', {}, `${g.power_w.toFixed(0)}${g.power_limit_w ? ` / ${g.power_limit_w.toFixed(0)}` : ''} W`) : null));
      })));
  }

  let detail = null;                                                // the open dialog: { build() -> Node | null, el }
  const compNamed = (name) => (sys?.components || []).find((x) => x.name === name);
  const healthById = (id) => (sys?.health || []).find((x) => x.id === id);
  const PROC_OF = { llm_server: 'LLM server', devices: 'Device agent' };    // health component -> process group, when it runs here
  function refreshDetail() {
    const next = detail && detail.build();
    if (next) morph(detail.el, next);
  }
  function openDetail(title, build) {
    const first = build();
    if (!first) return;
    const el = h('div', { class: 'stack' });
    detail = { build, el };
    morph(el, first);
    const dlg = modal({ title, body: el, wide: true, onClose: () => { detail = null; }, actions: [btn('Close', { onclick: () => dlg.close() })] });
  }
  const showComponent = (name) => openDetail(name, () => { const c = compNamed(name); return c ? componentBody(c) : null; });
  function healthBody(c) {
    const proc = PROC_OF[c.id] && compNamed(PROC_OF[c.id]);
    return h('div', { class: 'stack' },
      h('div', { class: 'health-line' }, h('span', { class: `chip ${STATE_CHIP[c.status]}` }, c.status), h('span', {}, c.summary), h('span', { class: 'chip neutral' }, c.kind)),
      Object.keys(c.details).length ? h('dl', { class: 'kv' }, Object.entries(c.details).flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, String(v))])) : null,
      proc ? h('div', { class: 'kv-group' }, h('h3', { class: 'kv-title' }, 'Processes on this machine'), componentBody(proc)) : null);
  }
  const showHealth = (id) => openDetail(healthById(id)?.name || id, () => { const c = healthById(id); return c ? healthBody(c) : null; });
  const STATE_CHIP = { ok: 'completed', degraded: 'paused', down: 'failed', unknown: 'neutral' };

  /** Main database: reachable, round trip, version, size, connections, and the link to its admin page (http/https only). */
  function databaseCard() {
    if (!db) return null;
    const link = /^https?:\/\//i.test(db.admin_url || '') ? db.admin_url : null;
    const rows = [['Engine', db.backend === 'postgresql' ? 'PostgreSQL' : db.backend === 'sqlite' ? 'SQLite' : db.backend], ['Version', db.version || '—'],
      ['Location', db.backend === 'sqlite' ? db.database : `${db.host || '—'}${db.port ? `:${db.port}` : ''} / ${db.database || '—'}`],
      ['Round trip', db.latency_ms != null ? `${db.latency_ms} ms` : '—'], ['Size', db.size_bytes != null ? fmtBytes(db.size_bytes) : '—']];
    if (db.max_connections != null) rows.push(['Server connections', `${db.connections} / ${db.max_connections}`]);
    if (db.pool) rows.push(['App pool', `${db.pool.in_use} in use of ${db.pool.size}${db.pool.overflow > 0 ? ` (+${db.pool.overflow} overflow)` : ''}`]);
    return h('div', { class: 'card', id: 'database-card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Database'),
      h('span', { class: `chip ${db.ok ? 'completed' : 'failed'}` }, db.ok ? 'healthy' : 'down'),
      h('div', { class: 'right' }, link
        ? h('a', { class: 'btn', id: 'database-admin-link', href: link, target: '_blank', rel: 'noopener noreferrer', title: 'Open the database admin page in a new tab' }, icon('code'), h('span', {}, 'Database admin'))
        : h('span', { class: 'faint', title: 'Set database.admin_url in config.yaml' }, 'no admin page linked'))),
      h('div', { class: 'card-body' }, db.error ? h('div', { class: 'callout danger', role: 'alert' }, db.error) : null,
        h('dl', { class: 'kv' }, rows.flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, String(v))]))));
  }

  function healthCard() {
    const items = sys?.health || [];
    if (!items.length) return null;
    const bad = items.filter((c) => c.status === 'down' || c.status === 'degraded').length;
    return h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Component health'),
      h('span', { class: `chip ${bad ? 'failed' : 'completed'}` }, bad ? `${bad} need attention` : 'all healthy')),
      h('div', { class: 'card-body flush', id: 'health-list' }, items.map((c) => h('div', { class: 'list-row clickable', tabindex: '0', role: 'button', title: `Details of ${c.name}`,
        onclick: () => showHealth(c.id), onkeydown: (e) => { if (e.key === 'Enter') showHealth(c.id); } },
        h('span', { class: `dot ${c.status === 'ok' ? 'ok' : c.status === 'unknown' ? '' : 'bad'}` }),
        h('div', { class: 'grow' }, h('b', {}, c.name), h('div', { class: 'faint' }, c.summary)),
        h('span', { class: 'chip neutral' }, c.kind), h('span', { class: `chip ${STATE_CHIP[c.status]}` }, c.status)))));
  }

  function componentBody(c) {
    const l = c.name === 'LLM server' ? sys?.llm_server : null; const m = l?.metrics || {};
    const th = (x, num) => h('th', { scope: 'col', class: num ? 'num' : '' }, x);
    const summary = [['Processes', String(c.processes)], ['Threads', String(c.threads ?? '—')], ['CPU', `${c.cpu_percent.toFixed(1)} %`],
      ['Memory', fmtBytes(c.rss_mb * 1048576)], ['GPU memory', c.gpu_memory_mb != null ? fmtBytes(c.gpu_memory_mb * 1048576) : '—']];
    if (l) summary.push(['Model', l.model || '—'], ['Reachable', l.reachable ? 'yes' : 'no'], ['Requests running', String(m.requests_running ?? '—')],
      ['Requests waiting', String(m.requests_waiting ?? '—')], ['KV cache used', m.kv_cache_percent != null ? `${m.kv_cache_percent.toFixed(0)} %` : '—']);
    return h('div', { class: 'stack' },
      h('dl', { class: 'kv' }, summary.flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, v)])),
      h('div', { class: 'table-wrap' }, h('table', { class: 'data' },
        h('thead', {}, h('tr', {}, th('PID', true), th('CPU', true), th('Memory', true), th('Threads', true), th('GPU', true), th('Command'))),
        h('tbody', {}, (c.details || []).map((d) => h('tr', {}, h('td', { class: 'num' }, String(d.pid)), h('td', { class: 'num' }, `${d.cpu_percent.toFixed(1)} %`),
          h('td', { class: 'num' }, fmtBytes(d.rss_mb * 1048576)), h('td', { class: 'num' }, String(d.threads)),
          h('td', { class: 'num' }, d.gpu_memory_mb != null ? fmtBytes(d.gpu_memory_mb * 1048576) : '—'), h('td', {}, h('code', { class: 'cmd' }, d.command))))))));
  }

  function componentsCard() {
    const comps = sys?.components || [];
    if (!comps.length) return null;
    const th = (c, num) => h('th', { scope: 'col', class: num ? 'num' : '' }, c);
    return h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Resources by component'), h('span', { class: 'sub' }, 'processes on this machine')),
      h('div', { class: 'table-wrap' }, h('table', { class: 'data', id: 'components-table' },
        h('thead', {}, h('tr', {}, th('Component'), th('Processes', true), th('CPU', true), th('Memory', true), th('GPU memory', true))),
        h('tbody', {}, comps.map((c) => h('tr', { class: 'clickable', tabindex: '0', title: `Details of ${c.name}`, onclick: () => showComponent(c.name), onkeydown: (e) => { if (e.key === 'Enter') showComponent(c.name); } }, h('td', {}, h('strong', {}, c.name)), h('td', { class: 'num' }, String(c.processes)),
          h('td', { class: 'num' }, `${c.cpu_percent.toFixed(1)} %`), h('td', { class: 'num' }, fmtBytes(c.rss_mb * 1048576)),
          h('td', { class: 'num' }, c.gpu_memory_mb != null ? fmtBytes(c.gpu_memory_mb * 1048576) : '—')))))),
      h('p', { class: 'faint card-note' }, 'Click a row for its processes. CPU is the share of one core (200 % = two cores busy). Components running in another container or machine are not listed here; the GPU table covers them.'));
  }

  /** Voice: chosen engines, whether voice can start, local model files, and the Whisper container when it is the STT. */
  function voiceCard() {
    if (!voice) return null;
    const w = voice.whisper_server;
    const k = voice.kokoro_server;
    const rows = [['Speech to text', voice.stt || '—'], ['Text to speech', voice.tts || '—'],
      ['Live captions', voice.partial_captions ? 'yes' : 'no (one request per utterance)'],
      ['Sessions', `${voice.active_sessions ?? 0} active (max ${voice.max_sessions_per_user ?? '—'} per user)`]];
    if (w) rows.push(['Whisper server', w.reachable ? `reachable, ${w.latency_ms} ms` : 'not reachable'], ['Whisper model', w.model], ['Whisper URL', w.url]);
    if (k) rows.push(['Kokoro server', k.reachable ? `reachable, ${k.latency_ms} ms` : 'not reachable'], ['Kokoro model', k.model], ['Kokoro URL', k.url]);
    for (const m of voice.local_models || []) rows.push([`${m.engine} model`, `${m.model}: ${m.downloaded ? (m.size_bytes != null ? fmtBytes(m.size_bytes) : 'downloaded') : 'not downloaded yet (fetched on first use)'}`]);
    const reason = voice.reason || (w && !w.reachable ? w.error : '') || (k && !k.reachable ? k.error : '');
    return h('div', { class: 'card', id: 'voice-card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Voice'),
      h('span', { class: `chip ${voice.ok ? 'completed' : 'failed'}` }, voice.ok ? 'healthy' : (voice.enabled === false ? 'off' : 'down'))),
      h('div', { class: 'card-body' }, reason ? h('div', { class: 'callout danger', role: 'alert' }, reason) : null,
        h('dl', { class: 'kv' }, rows.flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, String(v))]))));
  }

  /** One real call to one provider, only when the admin asks (it may spend quota and sends a fixed query outside). */
  async function probe(family, name, button) {
    const ok = await confirmDialog({ title: `Probe ${name}?`, confirmLabel: 'Probe',
      message: `Makes ONE real call to the '${name}' ${family} provider (a fixed public place or a neutral query). It may count against its quota. At most one probe per provider per minute; the result does not change readiness.` });
    if (!ok) return;
    button.disabled = true;
    try {
      const r = await post(`/admin/providers/${encodeURIComponent(family)}/${encodeURIComponent(name)}/probe`);
      toast(r.ok ? `${name} answered in ${r.latency_ms} ms` : `${name}: ${r.message}`, r.ok ? 'success' : 'error');
      load(true);
    } catch (e) { toast(e.message || 'Probe failed', 'error'); }
    finally { button.disabled = false; }
  }

  /** Maps and web search providers: readiness of every one, allowance, circuit, last failure and last probe (PAI-BIP-010). */
  function providersCard() {
    const fams = providers?.families || [];
    if (!fams.length) return null;
    const th = (x) => h('th', { scope: 'col' }, x);
    return h('div', { class: 'card', id: 'providers-card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Providers'), h('span', { class: 'sub' }, 'from configuration; no call is made unless you probe')),
      h('div', { class: 'card-body' }, fams.map((f) => h('div', { class: 'provider-family' },
        h('h3', { class: 'kv-title' }, `${f.family} · ${modeText(f)}`),
        h('div', { class: 'table-wrap' }, h('table', { class: 'data' },
          h('thead', {}, h('tr', {}, th('Provider'), th('Readiness'), th('Last failure'), th('Last probe'), th(''))),
          h('tbody', {}, providerRows(f).map((r) => {
            const b = btn('Probe', { size: 'sm', ic: 'activity', title: `One real call to ${r.provider}`, onclick: (e) => probe(f.family, r.provider, e.currentTarget) });
            return h('tr', {}, h('td', {}, h('b', {}, r.provider), r.inUse ? h('span', { class: 'chip info' }, 'in use') : null),
              h('td', {}, h('span', { class: `chip ${r.chip.cls}`, title: r.chip.title }, r.chip.label), r.circuit ? h('span', { class: 'chip paused' }, `circuit ${r.circuit}`) : null,
                r.chip.title && r.chip.title !== r.chip.label ? h('div', { class: 'faint' }, r.chip.title) : null,
                r.quota ? h('div', { class: 'faint' }, r.quota) : null),
              h('td', {}, r.lastFailure || '—'), h('td', {}, r.probe || '—'), h('td', {}, b));
          }))))))));
  }

  function llmCard() {
    const l = sys?.llm_server;
    if (!l) return null;
    const m = l.metrics || {}; const pr = (sys.components || []).find((c) => c.name === 'LLM server');
    const rows = [['Status', l.reachable ? 'reachable' : 'not reachable'], ['Model', l.model || '—'],
      ['Requests running', m.requests_running ?? '—'], ['Requests waiting', m.requests_waiting ?? '—'],
      ['KV cache used', m.kv_cache_percent != null ? `${m.kv_cache_percent.toFixed(0)} %` : '—']];
    if (pr && pr.source === 'metrics') rows.push(['Server CPU', pr.cpu_percent != null ? `${pr.cpu_percent} %` : '—'], ['Server memory', fmtBytes(pr.rss_mb * 1048576)], ['Measured from', 'its own /metrics (API process)']);
    else if (pr) rows.push(['Server processes', String(pr.processes)], ['Server CPU', `${pr.cpu_percent} %`], ['Server memory', fmtBytes(pr.rss_mb * 1048576)],
      ...(pr.gpu_memory_mb != null ? [['Server GPU memory', fmtBytes(pr.gpu_memory_mb * 1048576)]] : []));
    for (const g of l.gpus || []) rows.push([`GPU ${g.index} usage`, `${pctText(g.utilization_percent)} % busy`], [`GPU ${g.index} memory`, `${fmtBytes(g.memory_used_mb * 1048576)} / ${fmtBytes(g.memory_total_mb * 1048576)}`]);
    return h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'LLM server'), h('span', { class: `chip ${l.reachable ? 'completed' : 'failed'}` }, l.reachable ? 'up' : 'down')),
      h('div', { class: 'card-body' }, h('dl', { class: 'kv' }, rows.flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, String(v))])),
        (l.gpus || []).length ? null : h('p', { class: 'faint' }, 'GPU rows need the backend to see the GPUs and PAI_LLM_GPU_INDEXES to name the server\'s (see docs/installation/local-models.md).')));
  }

  function render(o) {
    const fresh = h('div', { class: 'stack' });
    const t = o.tasks;
    const stats = h('div', { class: 'grid stats' },
      statCard('Active tasks', 'tasks', fmtNumber(o.active_tasks), '', sparkline(hist.active), `${t.running} running · ${t.queued + t.initialized + t.pending + t.created} waiting`),
      statCard('Running DAGs', 'dags', fmtNumber(o.active_dags), '', null, `${fmtNumber(o.dags_in_history)} finished in history`),
      statCard('Devices online', 'devices', `${o.devices.connected}`, `/ ${o.devices.total}`, null, o.devices.connected ? 'connected now' : 'no device connected'),
      statCard('Voice sessions', 'mic', fmtNumber(o.voice.active_sessions), '', null, o.voice.available ? `${o.voice.stt} → ${o.voice.tts}` : 'unavailable'),
      statCard('Memory (RSS)', 'cpu', o.process.rss_mb.toFixed(0), 'MB', sparkline(hist.rss), `${o.process.asyncio_tasks} tasks · ${o.process.threads} threads`),
      ...systemCards());

    // task status distribution
    const total = STATUS_ORDER.reduce((a, k) => a + (t[k] || 0), 0) || 1;
    let bar; let distLegend;
    if (isQuiet()) {                                     // board AdminResources: a rounded 12 px bar, 8 px swatches with counts
      const swatch = (k, cls) => { const el = h('span', { class: cls }); el.style.background = STATUS_COLOR[k]; return el; };
      bar = h('div', { class: 'q-dist', role: 'img', 'aria-label': 'Task status distribution' },
        STATUS_ORDER.filter((k) => t[k] > 0).map((k) => { const el = swatch(k, 'q-dist-part'); el.style.width = `${(t[k] / total) * 100}%`; el.title = `${k}: ${fmtNumber(t[k])}`; return el; }));
      distLegend = h('div', { class: 'q-dist-legend' }, STATUS_ORDER.filter((k) => t[k]).map((k) => h('span', {}, swatch(k, 'sw'), k, ' ', h('b', {}, fmtNumber(t[k])))));
    } else {
      bar = s('svg', { viewBox: '0 0 100 3', preserveAspectRatio: 'none', width: '100%', height: 12, role: 'img', 'aria-label': 'Task status distribution' });
      let x = 0;
      STATUS_ORDER.forEach((k) => { const w = ((t[k] || 0) / total) * 100; if (w > 0) { bar.append(s('rect', { x, y: 0, width: w, height: 3, fill: STATUS_COLOR[k] })); x += w; } });
      distLegend = h('div', { class: 'row' }, STATUS_ORDER.filter((k) => t[k]).map((k) => h('span', { class: 'row' }, h('span', { class: `chip ${k}` }, k), h('b', {}, fmtNumber(t[k])))));
    }
    const dist = h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Task status'), h('span', { class: 'sub' }, `${fmtNumber(total)} total`)),
      h('div', { class: 'card-body stack' }, bar, distLegend));

    const procLegend = () => h('div', { class: 'right legend-inline' }, h('span', {}, h('i', { class: 'l1' }), 'RSS MB'), h('span', {}, h('i', { class: 'l2' }), 'async tasks'));
    const procSeries = [{ label: 'RSS MB', values: hist.rss, digits: 0 }, { label: 'async tasks', values: hist.tasks }];
    const chart = isQuiet()                              // board AdminResources: legend above the chart, inside the body
      ? h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Process resources'), h('span', { class: 'sub' }, 'last ~3 min')),
        h('div', { class: 'card-body' }, hist.rss.length < 2
          ? h('div', { class: 'state chart-wait' }, icon('activity'), h('p', {}, 'Collecting samples — the chart fills in every few seconds.'))
          : [procLegend(), normalizedLineChart({ series: procSeries.map((x, i) => ({ ...x, cls: `l${i + 1}` })), slots: MAX_POINTS, ariaLabel: 'Process resources over the last 3 minutes' })]))
      : h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Process resources'), h('span', { class: 'sub' }, 'last ~3 min'), procLegend()),
        h('div', { class: 'card-body' }, hist.rss.length < 2
          ? h('div', { class: 'state chart-wait' }, icon('activity'), h('p', {}, 'Collecting samples — the chart fills in every few seconds.'))
          : lineChart(procSeries)));

    const dot = (ok) => h('span', { class: `dot ${ok ? 'ok' : 'bad'}` });
    const comps = h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Components')),
      h('div', { class: 'card-body flush' },
        o.executors.map((e) => h('div', { class: 'list-row' }, dot(e.running), h('div', { class: 'grow' }, h('b', {}, e.name), h('div', { class: 'faint' }, e.kind)), h('span', { class: `chip ${e.running ? 'completed' : 'failed'}` }, e.running ? 'running' : 'stopped'))),
        h('div', { class: 'list-row' }, dot(o.voice.available), h('div', { class: 'grow' }, h('b', {}, 'Voice'), h('div', { class: 'faint' }, o.voice.available ? `STT ${o.voice.stt} · TTS ${o.voice.tts}` : o.voice.reason || 'unavailable')), h('span', { class: `chip ${o.voice.available ? 'completed' : 'failed'}` }, o.voice.available ? 'ready' : 'off')),
        h('div', { class: 'list-row' }, dot(o.test_capabilities_enabled), h('div', { class: 'grow' }, h('b', {}, 'Test capabilities'), h('div', { class: 'faint' }, 'admin.test.* for device-free demos')), h('span', { class: `chip ${o.test_capabilities_enabled ? 'info' : 'neutral'}` }, o.test_capabilities_enabled ? 'enabled' : 'disabled'))));

    const p = o.process;
    const vit = h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Process vitals')),
      h('div', { class: 'card-body' }, h('dl', { class: 'kv' },
        h('dt', {}, 'Uptime'), h('dd', {}, fmtDuration(p.uptime_seconds * 1000)), h('dt', {}, 'Resident memory'), h('dd', {}, `${p.rss_mb} MB`),
        h('dt', {}, 'Asyncio tasks'), h('dd', {}, String(p.asyncio_tasks)), h('dt', {}, 'Threads'), h('dd', {}, String(p.threads)),
        h('dt', {}, 'Open file descriptors'), h('dd', {}, p.open_fds ?? '—'), h('dt', {}, 'Tracked Python objects'), h('dd', {}, fmtNumber(p.gc_objects))),
        ...resourceGroups(o.resources).map((g) => h('div', { class: 'kv-group' }, h('h3', { class: 'kv-title' }, g.title),
          h('dl', { class: 'kv' }, g.rows.flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, v)]))))));

    // The cards differ a lot in height (and some are absent), so they flow into two balanced columns: in rows, each short
    // card left a gap as tall as its neighbour. Providers has wide rows, so it takes the full width.
    const cards = [databaseCard(), healthCard(), voiceCard(), chart, dist, componentsCard(), llmCard(), gpuCard(), comps, vit].filter(Boolean);
    const n = stats.children.length;
    stats.classList.add('rs-stats', n % 4 && n % 3 === 0 ? 'by-3' : 'by-4');      // no half-empty last row where it can be helped
    fresh.append(...[stats, h('div', { class: 'rs-flow' }, cards), providersCard()].filter(Boolean));
    morph(body, fresh);
    refreshDetail();
  }

  load();
  timer = every(load, 3000);
  return { unmount() { alive = false; timer.stop(); } };
}
