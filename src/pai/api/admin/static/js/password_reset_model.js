// Pure helpers behind the Users page's "Reset password" action (PAI-SEC-013): what the admin is shown once.

/** Minutes (rounded up, at least 0) until `expiresAt` (ISO string) measured from `now` (ms since epoch). */
export function minutesLeft(expiresAt, now = Date.now()) {
  const t = Date.parse(expiresAt || '');
  if (Number.isNaN(t)) return null;
  return Math.max(0, Math.ceil((t - now) / 60000));
}

/** The plain sentence under the code: who it is for, how long it works, and that it works once. */
export function resetCodeMessage(email, expiresAt, now = Date.now()) {
  const left = minutesLeft(expiresAt, now);
  const when = left === null ? 'for a short time' : left === 1 ? 'for 1 minute' : `for ${left} minutes`;
  return `Give this code to ${email || 'the user'}. It works once, ${when}, with their email on the ` +
    '"Forgot password" screen. A new code replaces this one. It is not shown again.';
}
