// API client: base URL, bearer token (kept in localStorage, shared with admin.html), typed errors, visible failures.
import { openStream } from './sse.js';

const BASE = '/api/v1';
// Shared with the existing admin.html login (it owns sign-in / sign-out).
const TOKEN_KEY = 'pai_admin_token';
const EMAIL_KEY = 'pai_admin_email';

export class ApiError extends Error {
  constructor(status, message, { issues = [], body = null } = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.issues = issues;
    this.body = body;
  }
}

export const AUTH_EVENT = 'admin:unauthorized';
/** The server requires two-step verification for administrators and this one has not turned it on (PAI-SEC-014). */
export const TWO_FACTOR_SETUP_EVENT = 'admin:two-factor-setup';

export const session = {
  get token() { try { return localStorage.getItem(TOKEN_KEY) || null; } catch { return null; } },
  get user() { try { return { email: localStorage.getItem(EMAIL_KEY) || '' }; } catch { return { email: '' }; } },
  load() { return !!this.token; },
  save(token, email) {
    try { localStorage.setItem(TOKEN_KEY, token); localStorage.setItem(EMAIL_KEY, email || ''); } catch (e) { console.error('[admin] cannot persist session', e); }
  },
  clear() {
    try { localStorage.removeItem(TOKEN_KEY); localStorage.removeItem(EMAIL_KEY); } catch { /* ignore */ }
  },
};

export function describeError(status, body) {
  const d = body && body.detail !== undefined ? body.detail : body;
  if (d && typeof d === 'object' && !Array.isArray(d) && d.message) return { message: d.message, issues: d.issues || [] };
  if (Array.isArray(d)) {                                 // FastAPI validation errors
    const issues = d.map((e) => `${(e.loc || []).slice(1).join('.')}: ${e.msg}`);
    return { message: 'Invalid request', issues };
  }
  if (typeof d === 'string') return { message: d, issues: [] };
  return { message: `HTTP ${status}`, issues: [] };
}

export async function api(method, path, { body, params, signal, headers = {}, raw = false } = {}) {
  let url = BASE + path;
  if (params) {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== '') q.set(k, String(v));
    const qs = q.toString();
    if (qs) url += (url.includes('?') ? '&' : '?') + qs;
  }
  const init = { method, signal, headers: { Accept: 'application/json', ...headers } };
  if (session.token) init.headers.Authorization = `Bearer ${session.token}`;
  if (body !== undefined) {
    if (body instanceof Blob || body instanceof ArrayBuffer) init.body = body;
    else { init.body = JSON.stringify(body); init.headers['Content-Type'] = 'application/json'; }
  }
  let res;
  try {
    res = await fetch(url, init);
  } catch (e) {
    if (e.name === 'AbortError') throw e;
    console.error(`[admin] ${method} ${path} network error`, e);
    throw new ApiError(0, 'Cannot reach the server', { body: String(e) });
  }
  if (raw && res.ok) return res;
  let data = null;
  const text = await res.text();
  if (text) { try { data = JSON.parse(text); } catch { data = text; } }
  if (!res.ok) {
    const { message, issues } = describeError(res.status, data);
    console.error(`[admin] ${method} ${path} -> ${res.status}`, data);
    if (res.status === 403 && data && data.detail === 'two_factor_setup_required') window.dispatchEvent(new CustomEvent(TWO_FACTOR_SETUP_EVENT));
    else if (res.status === 401 || res.status === 403) { window.dispatchEvent(new CustomEvent(AUTH_EVENT)); }
    throw new ApiError(res.status, message, { issues, body: data });
  }
  return data;
}

export const get = (path, opts) => api('GET', path, opts);
export const post = (path, body, opts) => api('POST', path, { body: body ?? {}, ...opts });

// A stream that is refused with 401/403 means the session is gone: tell the shell once.
const guard = (onStatus = () => {}) => (st, info = {}) => {
  if (st === 'closed' && [401, 403].includes(info.error?.status)) window.dispatchEvent(new CustomEvent(AUTH_EVENT));
  onStatus(st, info);
};

/** Admin SSE (task.* / dag.*), authenticated with the Authorization header. */
export function openAdminEvents(onEvent, onStatus) {
  onStatus = guard(onStatus);
  return openStream(`${BASE}/admin/events`, { headers: { Authorization: `Bearer ${session.token}` }, onEvent, onStatus });
}

/** One-shot streamed POST (LLM test). Resolves when the stream ends. */
export function streamPost(path, body, onEvent, signal) {
  return new Promise((resolve, reject) => {
    const stream = openStream(BASE + path, {
      method: 'POST', body: JSON.stringify(body), reconnect: false,
      headers: { Authorization: `Bearer ${session.token}`, 'Content-Type': 'application/json' },
      onEvent, onStatus: (st, info) => { if (st === 'closed') (info.error ? reject(info.error) : resolve()); },
    });
    signal?.addEventListener('abort', () => stream.close());
  });
}

/** Sign in through the same endpoint the legacy page used; only administrators get a session. An account with
 *  two-step verification gets `{ two_factor_required, challenge_token }` back instead: finish with loginTwoFactor. */
export async function login(email, password) {
  const res = await fetch(`${BASE}/auth/login`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password }) });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(res.status, describeError(res.status, body).message);
  if (body.two_factor_required) return body;
  return finishLogin(body, email);
}

/** Second sign-in step (PAI-SEC-014): the challenge and a 6-digit code or a recovery code. Errors carry the API's
 *  refusal (`invalid_code`, `too_many_attempts`, `challenge_expired`) as their message. */
export async function loginTwoFactor(challengeToken, code, email) {
  const res = await fetch(`${BASE}/auth/login/two-factor`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ challenge_token: challengeToken, code }) });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(res.status, describeError(res.status, body).message);
  return finishLogin(body, email);
}

function finishLogin(body, email) {
  if (!body.is_admin) throw new ApiError(403, 'Account does not have admin access.');
  session.save(body.access_token, body.email || email);
  return body;
}

/** Sign out on the server: the stored token stops working at once (ISS-0443), then the local session is cleared.
 *  Best effort: a network failure still clears the local session. */
export async function logout() {
  const token = session.token;
  if (token) {
    try {
      await fetch(`${BASE}/auth/logout`, { method: 'POST', headers: { Authorization: `Bearer ${token}` }, keepalive: true });
    } catch { /* offline: the token still expires on its own */ }
  }
  session.clear();
}

/** Validate a stored token (same as the legacy boot()). Resolves to the user or throws. */
export async function whoAmI() {
  const me = await get('/auth/me');
  if (!me.is_admin) throw new ApiError(403, 'not admin');
  return me;
}

/** Live trace stream (SSE over fetch). Calls onEvent(parsedEvent) for each `data:` frame. Returns {close}. */
export function openTraceStream(onEvent, onStatus = () => {}) {
  onStatus = guard(onStatus);
  return openStream(`${BASE}/system/traces/stream`, { headers: { Authorization: `Bearer ${session.token}` },
    onEvent: (evt) => { if (evt && evt.data) onEvent(evt.data); }, onStatus });
}
