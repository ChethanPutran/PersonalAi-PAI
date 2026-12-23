// Pure helpers for the admin Alerts view (PAI-OBS-010, board AdminAlerts). No DOM: the view builds elements from what
// these return, and node tests cover them.

const OPEN = new Set(['firing', 'acknowledged']);

/** True while an alert still needs someone (firing or acknowledged). */
export function isOpen(alert) {
  return OPEN.has(alert?.state);
}

/** The dot colour of a Recent row: resolved = ok (green), otherwise by severity (critical red, warning amber, info blue). */
export function alertTone(alert) {
  if (!alert || alert.state === 'resolved') return 'ok';
  if (alert.severity === 'critical') return 'danger';
  if (alert.severity === 'warning') return 'warn';
  return 'info';
}

/** "Firing", "Acknowledged" or "Resolved" (the word under the title, never colour alone). */
export function stateLabel(state) {
  return { firing: 'Firing', acknowledged: 'Acknowledged', resolved: 'Resolved' }[state] || String(state || '');
}

/** The line shown for a resolved alert: why it closed ("cleared by itself", "rule switched off", "resolved by an admin"). */
export function resolvedHow(alert) {
  if (alert?.state !== 'resolved') return '';
  if (alert.resolved_by === 'auto') return 'cleared by itself';
  if (alert.resolved_by === 'rule_off') return 'rule switched off';
  return 'resolved by an admin';
}

/** Where a rule's alerts go: always the panel, and the admins' notification bell when `notify` is on. */
export function deliveryLabel(rule) {
  return rule?.notify ? 'In panel + bell' : 'In panel';
}

const UNIT_WORD = { minutes: 'minutes', percent: '%', ms: 'ms', calls: 'calls in a row', none: '' };

/** A threshold for display: "10 minutes", "80%", "500 ms"; '' for a rule without one. Whole numbers lose their ".0". */
export function thresholdText(value, unit) {
  if (unit === 'none' || value == null) return '';
  const n = Number(value);
  const v = Number.isInteger(n) ? String(n) : String(Math.round(n * 100) / 100);
  if (unit === 'percent') return `${v}%`;
  return `${v} ${UNIT_WORD[unit] || unit}`.trim();
}

/** The value typed in the threshold box, checked like the server does (0 .. 1 000 000; percent at most 100).
 *  Returns { value } or { error }. */
export function parseThreshold(text, unit) {
  const raw = String(text ?? '').trim();
  if (!raw) return { error: 'Enter a number.' };
  const n = Number(raw);
  if (!Number.isFinite(n) || n < 0) return { error: 'Enter a number of 0 or more.' };
  if (unit === 'percent' && n > 100) return { error: 'A percentage is at most 100.' };
  if (n > 1_000_000) return { error: 'That number is too large.' };
  return { value: n };
}

/** Alerts for the Recent card: `open` keeps firing and acknowledged ones; always newest first (by last_seen_at). */
export function recentAlerts(items, filter = 'open') {
  const list = (items || []).filter((a) => filter === 'all' || isOpen(a));
  return [...list].sort((a, b) => String(b.last_seen_at || '').localeCompare(String(a.last_seen_at || '')));
}

/** Number of alerts still open (the count shown next to "Recent"). */
export function openCount(items) {
  return (items || []).filter(isOpen).length;
}
