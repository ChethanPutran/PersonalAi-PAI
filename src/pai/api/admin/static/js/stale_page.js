// A tab that was open while the server was updated holds the old modules in memory. The next view it opens is new code
// that imports from them, and the browser refuses to link the two (a SyntaxError about a missing export). Loading the
// page again fixes it. Pure: main.js does the reload and keeps the time of the last one.
const AGAIN_AFTER_MS = 60_000;

/** Whether a view that could not be imported should reload the page: only for a link error, and never in a loop. */
export function shouldReload(error, lastReloadAt, now) {
  return error?.name === 'SyntaxError' && !(now - (Number(lastReloadAt) || 0) < AGAIN_AFTER_MS);
}
