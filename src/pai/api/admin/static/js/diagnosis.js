// "Why did this fail?" — turns GET /system/traces/{id}/diagnose into plain rows for the traces view. Pure (no DOM).

const CONFIDENCE = {
  high: 'High — one verified cause',
  medium: 'Medium — competing or circumstantial evidence',
  low: 'Low — only things that happened earlier, no verified link',
  unknown: 'Unknown — the record does not explain it',
};

export function confidenceLabel(c) { return CONFIDENCE[c] || String(c || 'unknown'); }

/** {headline, tone, confidence, cause, hint, evidence[], alternatives[{code,message,strength,evidence}], path[]} */
export function diagnosisRows(d) {
  if (!d) return { headline: 'No diagnosis', tone: 'muted', confidence: 'unknown', evidence: [], alternatives: [], path: [] };
  const cause = d.root_cause || null;
  return {
    headline: d.summary || (cause ? cause.message : 'The record does not explain this failure.'),
    tone: d.unknown ? 'muted' : (d.confidence === 'high' ? 'ok' : 'warn'),
    confidence: confidenceLabel(d.confidence),
    cause: cause ? cause.code : null,
    hint: cause ? cause.hint || '' : '',
    evidence: (d.evidence || []).map(String),
    alternatives: (d.alternatives || []).map((a) => ({ code: a.code, message: a.message, strength: a.strength, evidence: (a.evidence || []).map(String) })),
    path: cause ? cause.path || [] : [],
    failureId: d.failure_id || null,
    alsoFailed: d.also_failed || [],
  };
}
