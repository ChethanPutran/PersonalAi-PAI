// Live terminal: the small pure parts (URLs, frames, base64) so they can be unit-tested without a browser.
export const API_BASE = '/api/v1';

/** WebSocket URL of a terminal session. The ticket is single use; the login token never goes in a URL. */
export function streamUrl(loc, sessionId, ticket, cols, rows) {
  const scheme = loc.protocol === 'https:' ? 'wss' : 'ws';
  const q = new URLSearchParams({ ticket, cols: String(cols), rows: String(rows) });
  return `${scheme}://${loc.host}${API_BASE}/terminal/${encodeURIComponent(sessionId)}/stream?${q}`;
}

/** base64 output of the shell -> bytes (kept as bytes so a UTF-8 character split across frames still renders). */
export function decodeOutput(b64) {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

/** One frame from the backend, or null when it is not one we understand. */
export function parseFrame(text) {
  let f;
  try { f = JSON.parse(text); } catch { return null; }
  if (!f || typeof f !== 'object') return null;
  switch (f.type) {
    case 'ready': return { type: 'ready' };
    case 'pong': return { type: 'pong' };
    case 'output': return typeof f.data === 'string' ? { type: 'output', bytes: decodeOutput(f.data) } : null;
    case 'exit': return { type: 'exit', code: Number.isInteger(f.code) ? f.code : null, reason: String(f.reason || 'The session ended.') };
    default: return null;
  }
}

export const inputFrame = (data) => JSON.stringify({ type: 'input', data });
export const resizeFrame = (cols, rows) => JSON.stringify({ type: 'resize', cols, rows });
export const closeFrame = () => JSON.stringify({ type: 'close' });

/** Plain-words text for a failed open (the API's detail, or a fallback by status). */
export function openErrorText(status, message) {
  if (message) return message;
  if (status === 404) return 'This device is not yours, or no longer exists.';
  if (status === 409) return 'The device is offline.';
  if (status === 429) return 'Too many wrong passwords. Try again in a few minutes.';
  return `Could not open the terminal (HTTP ${status}).`;
}
