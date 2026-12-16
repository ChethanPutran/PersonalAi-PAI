// Pure helpers behind the LLM test window (no DOM): what to show from one /admin/test/llm/run answer.

/** The model's hidden reasoning from the raw reply, if the server returned it separately (vLLM: reasoning_content / reasoning). */
export function reasoningOf(result) {
  const m = result?.wire?.response?.body?.choices?.[0]?.message;
  const text = m?.reasoning_content ?? m?.reasoning;
  return typeof text === 'string' && text.trim() ? text : '';
}

/** One short line for the history list. */
export function historyLabel(result) {
  const text = (result?.response?.content || result?.error || '').replace(/\s+/g, ' ').trim();
  return `${result?.role || 'default'} · ${result?.model || '?'} · ${Math.round(result?.elapsed_ms || 0)} ms${text ? ` · ${text.slice(0, 48)}${text.length > 48 ? '…' : ''}` : ''}`;
}

/** Chips for the top of the result: [{label, kind}] (kind = a status-chip class). */
export function summaryChips(result) {
  if (!result) return [];
  const u = result.response?.usage;
  const chips = [{ label: result.ok ? 'ok' : 'failed', kind: result.ok ? 'completed' : 'failed' },
    { label: `${result.provider || '?'} · ${result.model || '?'}`, kind: 'info' },
    { label: `${Math.round(result.elapsed_ms || 0)} ms`, kind: 'neutral' }];
  if (u) chips.push({ label: `${u.prompt_tokens ?? '?'} in / ${u.completion_tokens ?? '?'} out`, kind: 'neutral' });
  if (result.response?.finish_reason) chips.push({ label: `finish: ${result.response.finish_reason}`, kind: result.response.finish_reason === 'length' ? 'paused' : 'neutral' });
  return chips;
}

/** A plain-language hint when the answer looks wrong, else ''. */
export function hintFor(result) {
  if (!result || !result.ok) return '';
  const content = (result.response?.content || '').trim();
  if (!content && reasoningOf(result)) return 'The reply is empty: the model used all max_tokens thinking. Turn thinking off (Settings: the thinking switch of the provider in llm_providers, or the box above) or raise max tokens.';
  if (!content && result.response?.finish_reason === 'length') return 'The reply is empty and was cut off by max tokens: raise it.';
  if (!content) return 'The model returned an empty reply.';
  if (result.response?.finish_reason === 'length') return 'The reply was cut off by max tokens. A planner plan cut off like this is invalid JSON: raise max tokens.';
  return '';
}

/** Pretty JSON for the request / raw reply blocks (never throws). */
export function pretty(value) {
  try { return JSON.stringify(value, null, 2); } catch { return String(value); }
}

/** The role option text: "planner → local · Qwen/Qwen3-32B-AWQ". */
export function roleLabel(r) {
  return r.provider ? `${r.role} → ${r.provider} · ${r.model || '(default)'}` : `${r.role} (not configured)`;
}
