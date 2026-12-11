// Plugin Lab (dev only, PAI-PLG-014): pure helpers: manifest -> view model, parameter defaults, run summaries.

const RISK_KIND = { low: 'completed', medium: 'paused', high: 'failed', critical: 'failed' };
export const riskKind = (risk) => RISK_KIND[String(risk || '').toLowerCase()] || 'pending';

/** Label/value rows for the manifest's identity block (only what the manifest has). */
export function metaRows(manifest, info = {}) {
  const m = manifest || {};
  const rt = m.runtime || info.runtimeSpec || {};
  const rows = [
    ['Id', m.id || info.id], ['Name', m.name || info.name], ['Version', m.version || info.version],
    ['Description', m.description || info.description],
    ['Schema version', m.schemaVersion ?? info.schemaVersion],
    ['Runtime', [rt.kind, rt.nativeModule].filter(Boolean).join(' · ')],
    ['Min PAI version', rt.minPaiVersion], ['Min app version', rt.minAppVersion],
    ['Device types', (m.deviceTypes || info.deviceTypes || []).join(', ')],
    ['Platforms', Object.keys(m.platforms || info.platforms || {}).join(', ')],
    ['Permissions', (m.permissions || info.permissions || []).join(', ')],
    ['Dependencies', (m.dependencies || []).join(', ')],
    ['Post-install', (m.postInstall || []).map((c) => (Array.isArray(c) ? c.join(' ') : c)).join(' ; ')],
  ];
  return rows.filter(([, v]) => v !== undefined && v !== null && v !== '').map(([label, value]) => ({ label, value: String(value) }));
}

/** One row per parameter of a capability's JSON schema. */
export function paramRows(schema) {
  const props = (schema && schema.properties) || {};
  const required = new Set((schema && schema.required) || []);
  return Object.entries(props).map(([name, p]) => ({
    name, type: p.type === 'array' && p.items?.type ? `array<${p.items.type}>` : (p.type || 'any'),
    required: required.has(name), description: p.description || '',
    default: p.default, enum: p.enum || null, sensitive: !!p.sensitive, isFile: p['x-pai-kind'] === 'file',
  }));
}

/** Cards for the Capabilities / Manifest tabs. */
export function capabilityCards(capabilities) {
  return (capabilities || []).map((c) => ({
    id: c.id, description: c.description || '', risk: c.risk || null, riskKind: riskKind(c.risk),
    confirm: !!c.requires_confirmation, permissions: c.permissions || [], params: paramRows(c.parameters),
    hasOutput: !!c.output_schema, output: c.output_schema || null,
  }));
}

const TYPE_DEFAULT = { string: '', integer: 0, number: 0, boolean: false, array: [], object: {} };

/** A starting parameter object: required parameters (and any with a default), filled by default/enum/type. */
export function defaultParams(schema) {
  const out = {};
  const required = new Set((schema && schema.required) || []);
  for (const [name, p] of Object.entries((schema && schema.properties) || {})) {
    if (p.default !== undefined && p.default !== null) out[name] = p.default;
    else if (required.has(name)) out[name] = p.enum?.length ? p.enum[0] : (TYPE_DEFAULT[p.type] ?? '');
  }
  return out;
}

/** Parse the raw-JSON box: { ok, value } or { ok: false, error }. Must be an object. */
export function parseParams(text) {
  const t = (text || '').trim();
  if (!t) return { ok: true, value: {} };
  try {
    const v = JSON.parse(t);
    if (v === null || typeof v !== 'object' || Array.isArray(v)) return { ok: false, error: 'Parameters must be a JSON object' };
    return { ok: true, value: v };
  } catch (e) { return { ok: false, error: e.message }; }
}

/** Chips for one manual run: status, time, executor, device. */
export function runChips(run) {
  if (!run) return [];
  const kind = run.status === 'completed' ? 'completed' : run.status === 'waiting' ? 'paused' : 'failed';
  const chips = [{ kind, label: run.status }, { kind: 'pending', label: `${Math.round(run.duration_ms ?? 0)} ms` }];
  if (run.executor_id) chips.push({ kind: 'pending', label: `executor: ${run.executor_id}` });
  if (run.device_id) chips.push({ kind: 'pending', label: `device: ${run.device_id}` });
  return chips;
}

/** Verdict lines for an LLM test. */
export function askVerdict(res) {
  if (!res) return [];
  const lines = [];
  const used = res.capabilities_used || [];
  lines.push({ kind: used.length ? 'completed' : 'paused', text: used.length ? `Planner chose: ${used.join(', ')}` : 'Planner chose no capability' });
  if (res.matched_expected === true) lines.push({ kind: 'completed', text: 'Matched the expected capability' });
  if (res.matched_expected === false) lines.push({ kind: 'failed', text: 'Did NOT choose the expected capability' });
  if ((res.outside_plugin || []).length) lines.push({ kind: 'paused', text: `Outside this plugin: ${res.outside_plugin.join(', ')}` });
  return lines;
}

/** Case-insensitive filter for the manifest search box. */
export function matchesQuery(card, q) {
  const s = String(q || '').trim().toLowerCase();
  if (!s) return true;
  return [card.id, card.description, ...card.params.map((p) => p.name)].some((x) => String(x).toLowerCase().includes(s));
}

// ---- live runs, "why did this fail?", saved cases ----

export const isActive = (run) => !!run && run.status === 'running';

/** Chips describing what a still-running run is doing right now (from run.live). */
export function liveChips(run) {
  if (!isActive(run)) return [];
  const live = run.live || {};
  const chips = [];
  if (live.waiting_for_approval) chips.push({ kind: 'paused', label: 'waiting for your approval in the app' });
  else if (live.task_status) chips.push({ kind: 'running', label: `task ${live.task_status}` });
  else chips.push({ kind: 'running', label: 'starting…' });
  if (live.executor_id) chips.push({ kind: 'pending', label: `executor: ${live.executor_id}` });
  if (live.device_id) chips.push({ kind: 'pending', label: `device: ${live.device_id}` });
  if (live.elapsed_s !== undefined && live.elapsed_s !== null) chips.push({ kind: 'pending', label: `${live.elapsed_s} s` });
  if (live.progress !== null && live.progress !== undefined) chips.push({ kind: 'pending', label: `progress: ${typeof live.progress === 'object' ? JSON.stringify(live.progress) : live.progress}` });
  return chips;
}

/** The "Why did this fail?" link is offered once a run ended badly and left a trace. */
export const canExplain = (run) => !!run && !!run.trace_id && ['failed', 'waiting', 'cancelled'].includes(run.status);

/** Chip for a saved case's last verdict. */
export function caseChip(c) {
  const r = c && c.last_result;
  if (!r) return { kind: 'pending', label: 'not run' };
  if (r.error) return { kind: 'failed', label: 'error' };
  return r.passed ? { kind: 'completed', label: 'pass' } : { kind: 'failed', label: 'fail' };
}

/** One line saying what a case expects. */
export const caseExpectation = (c) => (c && c.expected_capability ? `expects ${c.expected_capability}` : 'expects any capability of this plugin');

/** "3/5 passed" for a run of cases. */
export const casesSummary = (out) => (out && out.total ? `${out.passed}/${out.total} passed` : 'no cases run');

/** Why a case failed, in a few words (for the list). */
export function caseWhy(c) {
  const r = c && c.last_result;
  if (!r || r.passed) return '';
  if (r.error) return r.error;
  const parts = [];
  parts.push(r.capabilities_used?.length ? `chose ${r.capabilities_used.join(', ')}` : 'chose nothing');
  if (r.outside_plugin?.length) parts.push(`outside the plugin: ${r.outside_plugin.join(', ')}`);
  return parts.join('; ');
}
