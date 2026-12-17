// Two-step verification at sign-in (PAI-SEC-014): the six digit boxes and the refusal messages. Pure: no DOM.

export const DIGITS = 6;

/** The boxes after typing or pasting `value` into box `index`: digits spread over the following boxes (a pasted
 *  "123456" fills all six), anything else is dropped. Returns the new boxes and the box to focus next. */
export function digitsAfterInput(digits, index, value) {
  const out = Array.from({ length: DIGITS }, (_, i) => (digits && digits[i]) || '');
  const typed = String(value ?? '').replace(/\D/g, '');
  if (!typed) { out[index] = ''; return { digits: out, focus: index }; }
  let at = index;
  for (const ch of typed) { if (at >= DIGITS) break; out[at] = ch; at += 1; }
  return { digits: out, focus: Math.min(at, DIGITS - 1) };
}

/** The code the boxes hold, or '' while one is empty. */
export function codeOf(digits) {
  const all = Array.from({ length: DIGITS }, (_, i) => (digits && digits[i]) || '');
  return all.every((d) => /^\d$/.test(d)) ? all.join('') : '';
}

/** A recovery code as typed: letters and digits, upper case, grouped XXXX-XXXX once eight are there. */
export function normalizeRecovery(value) {
  const raw = String(value ?? '').toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 8);
  return raw.length > 4 ? `${raw.slice(0, 4)}-${raw.slice(4)}` : raw;
}

const MESSAGES = {
  invalid_code: 'That code is not right. Check the time on your phone and try the newest code.',
  too_many_attempts: 'Too many wrong codes. Wait five minutes, then sign in again.',
  challenge_expired: 'This sign-in took too long. Sign in again.',
  two_factor_setup_required: 'This server requires two-step verification for administrators. Turn it on in your Settings, then sign in again.',
};

/** Plain words for a refusal detail from the API. */
export function twoFactorMessage(detail) {
  return MESSAGES[detail] || (detail ? String(detail) : 'Verification failed. Try again.');
}
