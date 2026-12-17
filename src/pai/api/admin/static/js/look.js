// Which look the console draws (PAI-FE-011): the server stamps data-look="quiet|hud" on <html> before any script runs.
// Views never branch on the look for colours or sizes (css/quiet.css does that); they ask here only when the quiet
// boards place things differently (the account in the sidebar foot, the session-expired card, labelled buttons).

/** True when the page was served in the quiet look. A page without the attribute (an old cached copy) is the HUD. */
export function isQuiet(doc = globalThis.document) {
  return doc?.documentElement?.dataset?.look === 'quiet';
}
