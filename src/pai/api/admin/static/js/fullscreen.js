// Full-screen toggle for one element. Uses the browser Fullscreen API (Esc leaves it natively); where the API is missing or
// refused (some embedded browsers) it falls back to a fixed full-window layout (`.is-fullscreen`) that Esc also leaves.

const FALLBACK = 'is-fullscreen';

export function isFullscreen(el, doc = globalThis.document) {
  return !!el && (doc?.fullscreenElement === el || el.classList.contains(FALLBACK));
}

/** Enter full screen. Resolves to 'api' | 'fallback'. `onChange` is called after every enter/leave (also when the user presses Esc). */
export async function enterFullscreen(el, onChange = () => {}, doc = globalThis.document) {
  if (!el || isFullscreen(el, doc)) return isFullscreen(el, doc) ? (doc?.fullscreenElement === el ? 'api' : 'fallback') : 'fallback';
  if (typeof el.requestFullscreen === 'function') {
    try { await el.requestFullscreen(); onChange(true); return 'api'; } catch { /* refused: use the fallback below */ }
  }
  el.classList.add(FALLBACK);
  const onKey = (e) => { if (e.key === 'Escape') { e.preventDefault(); leaveFallback(); } };
  const leaveFallback = () => { el.classList.remove(FALLBACK); doc.removeEventListener('keydown', onKey, true); onChange(false); };
  el.__leaveFallback = leaveFallback;
  doc.addEventListener('keydown', onKey, true);
  onChange(true);
  return 'fallback';
}

export async function exitFullscreen(el, doc = globalThis.document) {
  if (!el) return;
  if (el.__leaveFallback && el.classList.contains(FALLBACK)) { el.__leaveFallback(); return; }
  if (doc?.fullscreenElement === el && typeof doc.exitFullscreen === 'function') { try { await doc.exitFullscreen(); } catch { /* already left */ } }
}

export async function toggleFullscreen(el, onChange, doc = globalThis.document) {
  return isFullscreen(el, doc) ? exitFullscreen(el, doc) : enterFullscreen(el, onChange, doc);
}
