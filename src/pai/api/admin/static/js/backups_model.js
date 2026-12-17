// Pure helpers for the admin Backups page (PAI-API-008, board AdminBackups). No DOM; node tests cover them.

const PART_WORDS = { settings: ['settings'], database: ['users'], memory: ['memory'], files: ['notes', 'documents'] };
const ORDER = ['settings', 'database', 'memory', 'files'];
const WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
export const KEEP_CHOICES = [7, 14, 30, 90];

/** "Settings, users, notes and documents" from a record's parts (the board's Includes column). */
export function includesText(parts) {
  const words = ORDER.filter((p) => (parts || []).includes(p)).flatMap((p) => PART_WORDS[p]);
  if (!words.length) return '—';
  const text = words.length === 1 ? words[0] : `${words.slice(0, -1).join(', ')} and ${words[words.length - 1]}`;
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** The status pill: its words and its chip class. */
export function statusPill(status) {
  if (status === 'succeeded') return { text: 'Succeeded', cls: 'ok' };
  if (status === 'failed') return { text: 'Failed', cls: 'failed' };
  return { text: 'Running', cls: 'running' };
}

/** "Every day at 03:00 UTC" / "Every Monday at 03:00 UTC" / "Off". */
export function scheduleText(cfg) {
  if (!cfg || !cfg.enabled) return 'Off';
  if (cfg.schedule === 'weekly') return `Every ${WEEKDAYS[cfg.weekday] || 'week'} at ${cfg.at} UTC`;
  return `Every day at ${cfg.at} UTC`;
}

/** The options of the Back up select: value + label, the current choice first-class. */
export function scheduleOptions(cfg) {
  const at = cfg?.at || '03:00';
  return [
    { value: 'off', label: 'Off (only when I click Back up now)' },
    { value: 'daily', label: `Every day at ${at} UTC` },
    { value: 'weekly', label: `Every ${WEEKDAYS[cfg?.weekday ?? 0]} at ${at} UTC` },
  ];
}

/** What the Back up select maps to in a PUT /admin/backups/schedule body. */
export function scheduleChange(value) {
  if (value === 'off') return { enabled: false };
  return { enabled: true, schedule: value === 'weekly' ? 'weekly' : 'daily' };
}

/** Keep options including the current value when it is not one of the presets. */
export function keepOptions(current) {
  const values = KEEP_CHOICES.includes(current) || !current ? KEEP_CHOICES : [...KEEP_CHOICES, current].sort((a, b) => a - b);
  return values.map((n) => ({ value: n, label: `The last ${n} backups` }));
}

/** The newest finished run (the Last backup card), or null. */
export function lastFinished(backups) {
  return (backups || []).find((b) => b.status !== 'running') || null;
}

/** "12.4 MB" style size. */
export function fmtBytes(n) {
  if (n == null || Number.isNaN(Number(n))) return '—';
  const v = Number(n);
  if (v < 1024) return `${v} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let x = v / 1024; let i = 0;
  while (x >= 1024 && i < units.length - 1) { x /= 1024; i += 1; }
  return `${x >= 10 ? Math.round(x) : x.toFixed(1)} ${units[i]}`;
}
