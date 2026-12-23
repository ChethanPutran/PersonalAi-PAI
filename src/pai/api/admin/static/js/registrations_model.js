// Pure helpers behind the Registrations page (PAI-SEC-016): how people join, who waits for approval, invite codes.

/** What each registration mode means, and which settings give it (security.authentication). */
export const MODES = {
  open: {
    label: 'Open',
    text: 'Anyone can create an account and use it at once.',
    how: 'allow_registration: true, registration_approval: false',
  },
  approval: {
    label: 'Admin approval',
    text: 'Anyone can register, but the account waits here until you approve it. People with an invite code skip the wait.',
    how: 'allow_registration: true, registration_approval: true',
  },
  invite_only: {
    label: 'Invite only',
    text: 'Only people with an invite code can create an account.',
    how: 'allow_registration: false',
  },
};

/** The mode's description, or a neutral one for a mode this page does not know. */
export function modeInfo(mode) {
  return MODES[mode] || { label: String(mode || 'unknown'), text: '', how: '' };
}

/** Chip kind and label for an invite's state. */
export function inviteChip(state) {
  if (state === 'active') return ['enabled', 'Active'];
  if (state === 'used') return ['completed', 'Used'];
  if (state === 'expired') return ['disabled', 'Expired'];
  return ['neutral', String(state || 'unknown')];
}

/** Who an invite is for: its address, or anyone. */
export function inviteFor(invite) {
  return invite && invite.email ? invite.email : 'Anyone';
}

/** Whole days (rounded up, at least 0) until `expiresAt` (ISO string) from `now` (ms since epoch); null for a bad date. */
export function daysLeft(expiresAt, now = Date.now()) {
  const t = Date.parse(expiresAt || '');
  if (Number.isNaN(t)) return null;
  return Math.max(0, Math.ceil((t - now) / 86400000));
}

/** The sentence under a new invite code: who it is for, how long it works, and that it is shown only once. */
export function inviteCodeMessage(invite, now = Date.now()) {
  const left = daysLeft(invite && invite.expires_at, now);
  const when = left === null ? 'for a limited time' : left === 1 ? 'for 1 day' : `for ${left} days`;
  const who = invite && invite.email ? `${invite.email} can` : 'Whoever you give it to can';
  return `${who} use this code once, ${when}, to create an account on the sign-up screen. ` +
    'It is not shown again: copy it now. You can withdraw it from the list while it is unused.';
}

/**
 * Read the invite form: `{ email, note, days }` as typed. Returns `{ body }` for POST /admin/registrations/invites or
 * `{ error }` with a plain message. Blank fields are left out (the server uses its defaults).
 */
export function inviteRequest({ email = '', note = '', days = '' } = {}, maxDays = 90) {
  const body = {};
  const e = String(email).trim();
  if (e) {
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(e)) return { error: 'Enter a valid email address, or leave it empty for anyone.' };
    body.email = e;
  }
  const n = String(note).trim();
  if (n) {
    if (n.length > 80) return { error: 'Keep the note to 80 characters.' };
    body.note = n;
  }
  const d = String(days).trim();
  if (d) {
    const v = Number(d);
    if (!Number.isInteger(v) || v < 1 || v > maxDays) return { error: `Days must be a whole number from 1 to ${maxDays}.` };
    body.days = v;
  }
  return { body };
}
