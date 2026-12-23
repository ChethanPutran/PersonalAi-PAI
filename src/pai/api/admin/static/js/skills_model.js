// Pure helpers for the admin Skills page (PAI-ORCH-023 5.6). No DOM; node tests cover them.

/** "3 of 10 failed (30%)", or "—" while no run has ended. */
export function failureText(use) {
  const ended = (use?.completed || 0) + (use?.failed || 0);
  return ended ? `${use.failed} of ${ended} failed (${Math.round((100 * use.failed) / ended)}%)` : '—';
}

/** Whether to point at it: at least 3 runs ended and more than half of them failed (the server's rule for owners). */
export function mostlyFails(use) {
  const ended = (use?.completed || 0) + (use?.failed || 0);
  return ended >= 3 && 2 * use.failed > ended;
}

/** The line about the skills people wrote: totals only. */
export function ownText(data) {
  if (!data?.own_skills && !data?.own?.runs) return 'Nobody has written a skill yet.';
  const count = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
  const { own } = data;
  return `${count(data.own_skills, 'skill')}, ${count(own.runs, 'run')} by ${count(own.users, 'user')}. ${own.completed + own.failed ? failureText(own) + '.' : ''}`.trim();
}
