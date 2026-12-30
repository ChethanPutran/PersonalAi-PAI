// How the tools for one request were chosen (span `capability_selector.select`, attribute `steps`): what each step was
// given, kept and left out. Pure logic, no DOM; shown in the Traces overview and in the span's detail.
const STEP_LABEL = { rag: 'Search by meaning (RAG)', keywords: 'Keyword search', llm: 'Model', tools: 'Words and meaning, tool by tool' };
const strings = (v) => (Array.isArray(v) ? v.map(String) : []);

const WHY = {
  rag_too_short: 'the request is too short to look up', rag_not_ready: 'the index was still being built', rag_failed: 'the embedding model did not answer',
  rag_no_match: 'nothing was close to the request', rag_follow_up: 'a follow-up cannot be looked up', nothing_to_cut: 'nearly every tool was needed',
  llm_failed: 'the model gave no answer in time', llm_no_family: 'the model named no tool family', llm_skipped: 'too few tools to choose from',
  too_short: 'the request is too short', no_match: 'no tool fits the words of the request', short_followup: 'a short follow-up means what was said before',
};

/** Tool ids by family: [{family, ids}], in name order. */
export function byFamily(ids) {
  const by = new Map();
  for (const id of ids) { const f = id.split('.')[0]; if (!by.has(f)) by.set(f, []); by.get(f).push(id); }
  return [...by].map(([family, list]) => ({ family, ids: list })).sort((x, y) => x.family.localeCompare(y.family));
}

/**
 * [{by, label, filtered, why, offered, ms, kept, leftOut, always}] in the order the steps ran; [] for a trace without them.
 * `filtered` false: the step could not tell and passed every tool on (`why`). `always`: families in `kept` that are shown
 * for every request, whatever the step chose.
 */
export function selectionSteps(a) {
  const always = new Set(strings(a?.always_offered));
  const steps = Array.isArray(a?.steps) ? a.steps.filter((s) => s && typeof s === 'object' && s.by) : [];
  return steps.map((s) => {
    const kept = byFamily(strings(s.kept));
    return { by: s.by, label: STEP_LABEL[s.by] || String(s.by), filtered: s.confident === true, why: s.confident === true ? null : WHY[s.reason] || String(s.reason || 'could not tell').replace(/_/g, ' '),
      offered: Number(s.offered) || 0, ms: typeof s.ms === 'number' ? s.ms : null, kept, keptCount: strings(s.kept).length, leftOut: byFamily(strings(s.left_out)), leftOutCount: strings(s.left_out).length,
      always: kept.map((g) => g.family).filter((f) => always.has(f)) };
  });
}
