// App shell: login gate (same token key as the legacy page), sidebar + top bar, hash router, shared live connections.
import { h, s as svg, clear } from './dom.js';
import { icon } from './icons.js';
import { session, login, loginTwoFactor, logout, whoAmI, get, openAdminEvents, ApiError, AUTH_EVENT, TWO_FACTOR_SETUP_EVENT } from './api.js';
import { DIGITS, digitsAfterInput, codeOf, normalizeRecovery, twoFactorMessage } from './two_factor_model.js';
import { every } from './poll.js';
import { toast, btn, busy } from './ui.js';
import { initials } from './format.js';
import { createStore } from './state.js';
import { createAdminData, fmtInterval } from './admindata.js';
import { installSelects } from './select.js';
import { isQuiet } from './look.js';
import { enableTableSorting } from './table_sort.js';
import { shouldReload } from './stale_page.js';

let aiWidget = null;   // the floating Ask AI bot (js/ai_widget.js), mounted once per signed-in shell
export const ROUTES = [
  { group: 'Observe' },
  { id: 'overview', label: 'Overview', ic: 'overview', title: 'Overview', mod: 'admin_overview' },
  { id: 'dags', label: 'Live DAGs', ic: 'dags', title: 'Live DAGs', mod: 'dags', badge: 'activeDags', hot: true },
  { id: 'active', label: 'Active Tasks', ic: 'tasks', title: 'Active Tasks', mod: 'tasks', badge: 'activeTasks', hot: true },
  { id: 'tasks', label: 'Tasks', ic: 'clock', title: 'Tasks', mod: 'alltasks', badge: 'tasksTotal' },
  { id: 'traces', label: 'Traces', ic: 'activity', title: 'Traces', mod: 'traces', badge: 'tracesTotal' },
  { id: 'graph', label: 'Graph', ic: 'dags', title: 'Request Graph', mod: 'graph' },
  { id: 'usage', label: 'Usage & Cost', ic: 'coins', title: 'LLM Usage & Cost', mod: 'usage' },
  { id: 'events', label: 'Events', ic: 'bolt', title: 'Live Events', mod: 'events' },
  { group: 'Manage' },
  { id: 'devices', label: 'Devices', ic: 'devices', title: 'Devices', mod: 'devices', badge: 'devicesTotal' },
  { id: 'plugins', label: 'Plugins', ic: 'puzzle', title: 'Plugins', mod: 'plugins', badge: 'pluginsTotal' },
  { id: 'skills', label: 'Skills', ic: 'sparkle', title: 'Skills', mod: 'skills' },
  { id: 'artifacts', label: 'Artifacts', ic: 'code', title: 'Held files (artifacts)', mod: 'artifacts' },
  { id: 'users', label: 'Users', ic: 'users', title: 'Users', mod: 'users', badge: 'usersTotal' },
  { id: 'registrations', label: 'Registrations', ic: 'lock', title: 'Registrations', mod: 'registrations', badge: 'usersPending', hot: true },
  { id: 'wakewords', label: 'Wake words', ic: 'mic', title: 'Wake-word requests', mod: 'wake_requests' },
  { id: 'settings', label: 'Settings', ic: 'sliders', title: 'Settings', mod: 'settings' },
  { id: 'audit', label: 'Audit log', ic: 'clipboard', title: 'Audit log', mod: 'audit' },
  { id: 'alerts', label: 'Alerts', ic: 'alert', title: 'Alerts', mod: 'alerts' },
  { id: 'backups', label: 'Backups', ic: 'database', title: 'Backups', mod: 'backups' },
  { group: 'Develop' },
  { id: 'playground', label: 'Playground', ic: 'flask', title: 'Playground', mod: 'playground' },
  { id: 'llmtest', label: 'LLM Test', ic: 'chat', title: 'LLM Test', mod: 'llm_test' },
  { id: 'codereview', label: 'Code Review', ic: 'code', title: 'Code Review', mod: 'code_review', dev: true },
  { id: 'memory', label: 'Memory', ic: 'database', title: 'Memory', mod: 'memory', dev: true },
  { id: 'resources', label: 'Resources', ic: 'cpu', title: 'Resources', mod: 'resources' },
  { id: 'raw', label: 'Raw JSON', ic: 'code', title: 'Raw JSON', mod: 'raw' },
];
const PAGES = ROUTES.filter((r) => r.id);

const root = document.getElementById('root');
const store = createStore({ conn: 'connecting', activeTasks: 0, activeDags: 0, tasksTotal: null, tracesTotal: null, devicesTotal: null, pluginsTotal: null, usersTotal: null, usersPending: 0, devTools: false, env: '' });
const bus = new EventTarget();                       // 'event' CustomEvents carry {event, data}
const adminData = createAdminData();
let stream = null; let current = null; let pollTimer = null; let started = false;

// ------------------------------------------------------------------ brand mark (arc-reactor style)
export function reactor() {
  const ring = (r, dash, cls, w = 1.4) => svg('circle', { cx: 32, cy: 32, r, fill: 'none', stroke: 'currentColor', 'stroke-width': w, 'stroke-dasharray': dash, class: cls, opacity: 0.8 });
  const ticks = svg('g', { stroke: 'currentColor', 'stroke-width': 1.2, opacity: 0.45 });
  for (let i = 0; i < 36; i++) {
    const a = (i / 36) * Math.PI * 2; const long = i % 3 === 0; const r1 = 28.5; const r2 = long ? 31.5 : 30;
    ticks.append(svg('line', { x1: 32 + Math.cos(a) * r1, y1: 32 + Math.sin(a) * r1, x2: 32 + Math.cos(a) * r2, y2: 32 + Math.sin(a) * r2 }));
  }
  const hex = svg('path', { d: 'M32 20l10.4 6v12L32 44l-10.4-6V26z', fill: 'none', stroke: 'currentColor', 'stroke-width': 1.4, opacity: 0.55 });
  return svg('svg', { class: 'reactor', viewBox: '0 0 64 64', role: 'img', 'aria-label': 'PAI' }, ticks, ring(24, '30 12 18 12', 'ring-a', 2), ring(18, '4 6', 'ring-b', 1.2), hex,
    svg('circle', { cx: 32, cy: 32, r: 5.5, fill: 'currentColor', class: 'core' }));
}

// ------------------------------------------------------------------ login (ids match the legacy page)
function renderLogin(message = '') {
  stopLive(); clear(root);
  const email = h('input', { class: 'input', id: 'login-email', type: 'email', autocomplete: 'username', required: true, placeholder: 'admin@example.com' });
  const pass = h('input', { class: 'input', id: 'login-password', type: 'password', autocomplete: 'current-password', required: true });
  const err = h('div', { class: 'callout danger hidden', id: 'login-error', role: 'alert' });
  const submit = btn('Sign in', { variant: 'primary' }); submit.type = 'submit'; submit.id = 'login-btn';
  const form = h('form', { class: 'stack', onsubmit: async (e) => {
    e.preventDefault(); err.classList.add('hidden');
    await busy(submit, async () => {
      try { const body = await login(email.value.trim(), pass.value); pass.value = ''; afterSignIn(body, email.value.trim()); }
      catch (ex) { err.textContent = ex instanceof ApiError ? ex.message : 'Sign-in failed'; err.classList.remove('hidden'); }
    });
  } },
  h('div', { class: 'field' }, h('label', { for: 'login-email' }, 'Email'), email),
  h('div', { class: 'field' }, h('label', { for: 'login-password' }, 'Password'), pass), err, submit);
  const forgot = h('button', { class: 'linkish login-link', type: 'button', id: 'login-forgot', onclick: () => renderForgot() }, 'Forgot password?');
  root.append(h('main', { class: 'login', id: 'login-overlay' }, h('div', { class: 'card login-card' }, brandMark(),
    h('div', {}, h('h1', {}, 'PAI Admin'), h('p', { class: 'sub' }, message || 'Sign in with an administrator account.')), form, forgot)));
  document.title = 'Sign in · PAI Admin';
  email.focus();
}

/** After the password: ask for the second step, say two-step verification must be set up first, or open the console. */
function afterSignIn(body, email) {
  if (body.two_factor_required) { renderTwoFactor(body.challenge_token, body.email || email); return; }
  if (body.two_factor_setup_required) { session.clear(); renderSetupRequired(); return; }
  start();
}

/** Two-step verification (PAI-SEC-014): six digit boxes in the quiet look (one field in the HUD), or a recovery code. */
function renderTwoFactor(challenge, email, useRecovery = false) {
  stopLive(); clear(root);
  const err = h('div', { class: 'callout danger hidden', id: 'tf-error', role: 'alert' });
  const fail = (msg) => { err.textContent = msg; err.classList.remove('hidden'); };
  const submit = btn('Verify', { variant: 'primary' }); submit.type = 'submit'; submit.id = 'tf-verify';
  let digits = Array(DIGITS).fill('');
  let field; let readCode;
  if (useRecovery) {
    const input = h('input', { class: 'input tf-recovery', id: 'tf-recovery', autocomplete: 'off', spellcheck: 'false', placeholder: 'XXXX-XXXX', 'aria-label': 'Recovery code' });
    input.addEventListener('input', () => { input.value = normalizeRecovery(input.value); });
    field = h('div', { class: 'field' }, h('label', { for: 'tf-recovery' }, 'Recovery code'), input);
    readCode = () => input.value;
  } else if (isQuiet()) {
    const boxes = digits.map((_, i) => h('input', { class: 'tf-digit', inputmode: 'numeric', autocomplete: i === 0 ? 'one-time-code' : 'off', maxlength: i === 0 ? String(DIGITS) : '1', 'aria-label': `Digit ${i + 1}`, 'data-i': String(i) }));
    const paint = () => boxes.forEach((b, i) => { b.value = digits[i]; });
    boxes.forEach((b, i) => {
      b.addEventListener('input', () => {
        const r = digitsAfterInput(digits, i, b.value); digits = r.digits; paint(); boxes[r.focus].focus();
        if (codeOf(digits)) form.requestSubmit();
      });
      b.addEventListener('keydown', (e) => { if (e.key === 'Backspace' && !b.value && i > 0) { digits[i - 1] = ''; paint(); boxes[i - 1].focus(); e.preventDefault(); } });
    });
    field = h('div', { class: 'tf-digits', role: 'group', 'aria-label': 'Verification code', id: 'tf-digits' }, boxes);
    readCode = () => codeOf(digits);
  } else {
    const input = h('input', { class: 'input', id: 'tf-code', inputmode: 'numeric', autocomplete: 'one-time-code', maxlength: '7', placeholder: '123456', 'aria-label': 'Verification code' });
    field = h('div', { class: 'field' }, h('label', { for: 'tf-code' }, 'Code'), input);
    readCode = () => input.value.replace(/\D/g, '');
  }
  const form = h('form', { class: 'stack', onsubmit: async (e) => {
    e.preventDefault(); err.classList.add('hidden');
    const code = readCode();
    if (!code) { fail(useRecovery ? 'Type a recovery code.' : 'Type all six digits.'); return; }
    await busy(submit, async () => {
      try { const body = await loginTwoFactor(challenge, code, email); afterSignIn(body, email); }
      catch (ex) {
        const detail = ex instanceof ApiError ? ex.message : '';
        if (detail === 'challenge_expired' || detail === 'too_many_attempts') { renderLogin(twoFactorMessage(detail)); return; }
        fail(twoFactorMessage(detail)); digits = Array(DIGITS).fill('');
        root.querySelectorAll('.tf-digit').forEach((b) => { b.value = ''; });
        root.querySelector('.tf-digit, #tf-code, #tf-recovery')?.focus();
      }
    });
  } }, field, err, submit);
  const swap = h('button', { class: 'linkish login-link', type: 'button', id: 'tf-swap', onclick: () => renderTwoFactor(challenge, email, !useRecovery) },
    useRecovery ? 'Use the code from your app' : 'Use a recovery code');
  const back = h('button', { class: 'linkish login-link', type: 'button', id: 'tf-back', onclick: () => renderLogin() }, 'Back to sign in');
  root.append(h('main', { class: 'login', id: 'two-factor-overlay' }, h('div', { class: 'card login-card' }, brandMark('lock', 'teal'),
    h('div', {}, h('h1', {}, 'Two-step verification'),
      h('p', { class: 'sub' }, useRecovery ? 'Enter one of the recovery codes you saved when you turned this on. Each works once.' : 'Enter the 6-digit code from your authenticator app.')),
    form, h('div', { class: 'login-links' }, swap, back))));
  document.title = 'Two-step verification · PAI Admin';
  root.querySelector('.tf-digit, #tf-code, #tf-recovery')?.focus();
}

/** The server requires two-step verification for administrators and this account has not turned it on. */
function renderSetupRequired() {
  stopLive(); clear(root);
  const back = h('button', { class: 'linkish login-link', type: 'button', id: 'tf-setup-back', onclick: () => renderLogin() }, 'Back to sign in');
  root.append(h('main', { class: 'login', id: 'two-factor-setup-overlay' }, h('div', { class: 'card login-card' }, brandMark('lock', 'orange'),
    h('div', {}, h('h1', {}, 'Turn on two-step verification'),
      h('p', { class: 'sub' }, twoFactorMessage('two_factor_setup_required'))),
    h('a', { class: 'btn primary', id: 'tf-setup-open', href: '/settings#security' }, 'Open Settings'), back)));
  document.title = 'Two-step verification required · PAI Admin';
}

/** The sign-in card's mark: the HUD's arc reactor, or the quiet look's accent tile. */
function brandMark(ic = 'target', tone = '') {
  return isQuiet() ? h('span', { class: `q-mark${tone ? ` tone-${tone}` : ''}`, 'aria-hidden': 'true' }, icon(ic)) : reactor();
}

/** "Forgot password?": PAI sends no e-mail, so another administrator makes a one-time code (Users, Reset password)
 *  and the person sets a new password with it on the public reset page (PAI-SEC-013). */
function renderForgot() {
  stopLive(); clear(root);
  const back = h('button', { class: 'linkish login-link', type: 'button', id: 'forgot-back', onclick: () => renderLogin() }, 'Back to sign in');
  root.append(h('main', { class: 'login', id: 'forgot-overlay' }, h('div', { class: 'card login-card' }, brandMark(),
    h('div', {}, h('h1', {}, 'Reset admin password'),
      h('p', { class: 'sub' }, 'PAI does not send e-mail. Ask another administrator for a one-time reset code (Users, then Reset password), then set a new password with it.')),
    h('a', { class: 'btn primary', id: 'forgot-open', href: '/reset-password' }, 'Open the reset page'), back)));
  document.title = 'Reset password · PAI Admin';
  back.focus();
}

/** Quiet look: the session ended (a 401/403 from the API or the event stream), so say so before asking to sign in. */
function renderExpired() {
  stopLive(); clear(root);
  const again = btn('Sign in again', { variant: 'primary', onclick: () => renderLogin() }); again.id = 'expired-signin';
  root.append(h('main', { class: 'login', id: 'expired-overlay' }, h('div', { class: 'card login-card' }, brandMark('clock', 'orange'),
    h('div', {}, h('h1', {}, 'Your session expired'),
      h('p', { class: 'sub' }, 'For your security you were signed out. Sign in again to continue.')), again)));
  document.title = 'Session expired · PAI Admin';
  again.focus();
}

// ------------------------------------------------------------------ shell
const DOT = { live: ['live', 'Live'], connecting: ['warn', 'Connecting…'], retrying: ['warn', 'Reconnecting…'], closed: ['bad', 'Offline'] };
const INTERVALS = [0, 1000, 2000, 5000, 10000, 30000, 60000];

/** Phones show each table row as a card; the label of a value is its column header. Views build their tables
 *  in many places, so label whatever appears (cheap, throttled to one pass per frame, attribute-only so no loop). */
function watchTables(view) {
  if (!view || typeof MutationObserver === 'undefined') return;
  let queued = false;
  const label = () => {
    queued = false;
    view.querySelectorAll('table.data').forEach((t) => {
      const heads = [...(t.tHead?.rows[0]?.cells || [])].map((th) => th.dataset.sortLabel || th.textContent.trim());   // not the sort arrow
      t.querySelectorAll('tbody tr').forEach((tr) => [...tr.cells].forEach((td, i) => {
        if (heads[i] && td.getAttribute('data-label') !== heads[i]) td.setAttribute('data-label', heads[i]);
      }));
    });
  };
  new MutationObserver(() => { if (!queued) { queued = true; requestAnimationFrame(label); } }).observe(view, { childList: true, subtree: true });
}

function renderShell() {
  clear(root);
  const nav = h('nav', { class: 'nav', 'aria-label': 'Primary' }, ROUTES.map((r) => r.group
    ? h('div', { class: 'nav-label' }, r.group)
    : h('a', { class: 'nav-item', href: `#/${r.id}`, 'data-view': r.id, 'data-route': r.id, title: r.label, hidden: r.dev ? true : null, 'data-dev': r.dev ? '1' : null },
      icon(r.ic), h('span', { class: 'label' }, r.label), r.badge ? h('span', { class: `nav-badge${r.hot ? ' hot' : ''}`, 'data-badge': r.badge, id: `count-${r.id}` }) : null)));
  const quiet = isQuiet();
  const brand = quiet
    ? h('div', { class: 'brand' }, h('span', { class: 'q-mark sm', 'aria-hidden': 'true' }, icon('target')), h('span', { class: 'brand-name' }, 'PAI'), h('span', { class: 'q-badge' }, 'Admin'))
    : h('div', { class: 'brand' }, reactor(), h('div', { class: 'brand-text' }, h('span', { class: 'brand-name' }, 'PAI'), h('span', { class: 'brand-sub' }, 'Admin console')));
  const foot = h('div', { class: 'sidebar-foot' }, quiet ? null : 'Personal AI runtime');
  const sidebar = h('aside', { class: 'sidebar', id: 'sidebar' }, brand, nav, foot);

  const dot = h('span', { class: 'dot', id: 'live-dot' }); const connText = h('span', { class: 'txt', id: 'live-text' }, 'Connecting…');
  const interval = h('select', { class: 'select', id: 'refresh-interval', 'aria-label': 'Auto-refresh interval', title: 'Auto-refresh interval for admin data',
    onchange: (e) => { const ms = parseInt(e.target.value, 10) || 0; adminData.setInterval(ms); toast(ms ? `Polling every ${fmtInterval(ms)}` : 'Polling disabled — use refresh', 'success'); } },
  INTERVALS.map((ms) => h('option', { value: String(ms) }, quiet ? (ms ? `Every ${fmtInterval(ms)}` : 'Paused') : (ms ? fmtInterval(ms) : 'off'))));
  interval.value = String(adminData.interval());
  const refreshNow = btn('', { ic: 'refresh', title: 'Refresh now', size: 'sm', variant: quiet ? 'ghost' : '', onclick: () => adminData.refresh() }); refreshNow.id = 'btn-refresh-now'; refreshNow.setAttribute('aria-label', 'Refresh now');
  const email = session.user?.email || 'admin';
  // Quiet look: the account sits in the sidebar foot (name over the environment), its menu opens upwards.
  const menuBtn = quiet
    ? h('button', { class: 'user-btn', 'aria-haspopup': 'menu', 'aria-expanded': 'false', id: 'user-btn' }, h('span', { class: 'avatar' }, initials(email)),
      h('span', { class: 'user-text' }, h('span', { id: 'admin-email' }, email), h('span', { class: 'user-sub', id: 'env-pill' }, '—')), icon('updown'))
    : h('button', { class: 'user-btn', 'aria-haspopup': 'menu', 'aria-expanded': 'false', id: 'user-btn' }, h('span', { class: 'avatar' }, initials(email)), h('span', { id: 'admin-email' }, email));
  const menu = h('div', { class: 'menu hidden', role: 'menu' }, h('div', { class: 'menu-head' }, email),
    h('button', { class: 'menu-item', role: 'menuitem', id: 'logout-btn', onclick: signOut }, icon('logout'), 'Sign out'));
  const closeMenu = () => { menu.classList.add('hidden'); menuBtn.setAttribute('aria-expanded', 'false'); };
  menuBtn.addEventListener('click', () => { const open = menu.classList.toggle('hidden') === false; menuBtn.setAttribute('aria-expanded', String(open)); if (open) menu.querySelector('a,button')?.focus(); });
  menu.addEventListener('keydown', (e) => { if (e.key === 'Escape') { closeMenu(); menuBtn.focus(); } });
  document.addEventListener('click', (e) => { if (!menuBtn.contains(e.target) && !menu.contains(e.target)) closeMenu(); });

  // Phones: the sidebar is a slide-out drawer (CSS) opened by this button; tapping the scrim, a link or Esc closes it.
  const navToggle = h('button', { class: 'nav-toggle', id: 'nav-toggle', type: 'button', 'aria-label': 'Open menu', 'aria-controls': 'sidebar', 'aria-expanded': 'false' }, icon('menu'));
  const scrim = h('div', { class: 'nav-scrim', 'aria-hidden': 'true' });
  const setNav = (open) => {
    document.getElementById('app')?.classList.toggle('nav-open', open);
    navToggle.setAttribute('aria-expanded', String(open)); navToggle.setAttribute('aria-label', open ? 'Close menu' : 'Open menu');
  };
  navToggle.addEventListener('click', () => setNav(!document.getElementById('app')?.classList.contains('nav-open')));
  scrim.addEventListener('click', () => setNav(false));
  sidebar.addEventListener('click', (e) => { if (e.target.closest('.nav-item')) setNav(false); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') setNav(false); });
  window.addEventListener('hashchange', () => setNav(false));

  const userMenu = h('div', { class: 'user-menu' }, menuBtn, menu);
  const topbar = quiet
    // Quiet: one "Live" field holding the connection state and the refresh interval, then a plain refresh button.
    ? h('header', { class: 'topbar' }, navToggle, h('h1', { class: 'topbar-title', id: 'page-title' }), h('div', { class: 'topbar-spacer' }),
      h('label', { class: 'q-live', for: 'refresh-interval' }, h('span', { class: 'conn', role: 'status' }, dot, connText), interval), refreshNow)
    : h('header', { class: 'topbar' }, navToggle, h('h1', { class: 'topbar-title', id: 'page-title' }), h('div', { class: 'topbar-spacer' }),
      h('span', { class: 'env-pill', id: 'env-pill' }, '—'),
      h('label', { class: 'poll', for: 'refresh-interval' }, h('span', { class: 'lbl' }, 'Poll'), interval, refreshNow),
      h('span', { class: 'conn', role: 'status' }, dot, connText), userMenu);
  if (quiet) foot.append(userMenu);
  root.append(h('div', { class: 'app', id: 'app' }, sidebar, topbar, h('main', { class: 'main', id: 'view', tabindex: '-1' }), scrim));
  enableTableSorting(document.getElementById('view'));            // click a column header to sort any data table (ISS-0382)
  watchTables(document.getElementById('view'));
  import('./ai_widget.js').then((m) => { aiWidget = m.mountAiWidget(document.getElementById('app'), { navigate }); }).catch((e) => console.error('[admin] Ask AI failed to load', e));
}

function paintStatus(st) {
  const [kind, text] = DOT[st.conn] || DOT.closed;
  const dot = document.getElementById('live-dot'); const label = document.getElementById('live-text');
  if (dot) dot.className = `dot ${kind}`;
  if (label) label.textContent = text;
  document.querySelectorAll('[data-badge]').forEach((b) => {
    const v = st[b.dataset.badge]; const hot = b.classList.contains('hot');
    b.textContent = v == null || (hot && v === 0) ? '' : String(v);
  });
  const env = document.getElementById('env-pill'); if (env && st.env) env.textContent = st.env;
}

// ------------------------------------------------------------------ router
export function navigate(path) { location.hash = `#/${path}`; }

const RELOADED_AT = 'pai.admin.reloadedAt';
// This tab still runs the code from before a server update: load the page again, at most once a minute.
function reloadIfStale(error) {
  try {
    if (!shouldReload(error, sessionStorage.getItem(RELOADED_AT), Date.now())) return false;
    sessionStorage.setItem(RELOADED_AT, String(Date.now()));
  } catch { return false; }   // no session storage: a reload could loop
  location.reload();
  return true;
}

async function route() {
  const [id, ...rest] = (location.hash.replace(/^#\/?/, '') || 'overview').split('/');
  const def = PAGES.find((r) => r.id === id) || PAGES[0];
  document.querySelectorAll('.nav-item').forEach((a) => (a.dataset.route === def.id ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current')));
  const title = document.getElementById('page-title'); if (title) title.textContent = def.title;
  document.title = `${def.title} · PAI Admin`;
  const container = document.getElementById('view'); if (!container) return;
  current?.unmount?.(); current = null; clear(container);
  const ticket = Symbol(); route.ticket = ticket;
  try {
    const mod = await import(`./views/${def.mod}.js`);
    if (route.ticket !== ticket) return;
    const view = await mod.mount(container, { bus, store, adminData, navigate, replace: (p) => history.replaceState(null, '', `#/${p}`), param: rest[0] || null, params: rest, toast, openAi: (id) => aiWidget?.open(id) });
    if (route.ticket !== ticket) { view?.unmount?.(); return; }
    current = view;
    container.focus({ preventScroll: true });
  } catch (e) {
    if (reloadIfStale(e)) return;
    console.error('[admin] view failed to load', def.id, e);
    container.append(h('div', { class: 'state error', role: 'alert' }, icon('alert'), h('h3', {}, 'This view failed to load'), h('p', {}, String(e.message || e))));
  }
}

// ------------------------------------------------------------------ live data
function startLive() {
  stream = openAdminEvents((evt) => bus.dispatchEvent(new CustomEvent('event', { detail: evt })),
    (st) => { store.set({ conn: st }); if (st === 'live') bus.dispatchEvent(new CustomEvent('reconnected')); });
  adminData.start();
  const poll = async () => {
    try {
      const o = await get('/admin/overview');
      document.querySelectorAll('[data-dev]').forEach((a) => { a.hidden = !o.dev_tools_enabled; });          // dev-only tabs (the server enforces it)
      store.set({ activeTasks: o.active_tasks, activeDags: o.active_dags, devTools: !!o.dev_tools_enabled, env: (o.test_capabilities_enabled || o.dev_tools_enabled) ? `dev · ${[o.test_capabilities_enabled && 'test caps', o.dev_tools_enabled && 'plugin lab'].filter(Boolean).join(' + ')}` : 'production' });
    } catch (e) { if (e.status !== 401 && e.status !== 403) console.error('[admin] overview poll failed', e); }
  };
  poll(); pollTimer = every(poll, 4000);
}
function stopLive() {
  stream?.close(); stream = null; pollTimer?.stop(); pollTimer = null; adminData.reset();
  current?.unmount?.(); current = null; started = false;
}

function signOut() { import('./ai_widget.js').then((m) => m.forgetAiHistory()).catch(() => {}); logout().finally(() => renderLogin('Signed out.')); }

async function start() {
  if (started) return;
  started = true;
  renderShell();
  paintStatus(store.get());
  startLive();
  window.removeEventListener('hashchange', route); window.addEventListener('hashchange', route);
  route();
}

store.subscribe(paintStatus);
adminData.subscribe(({ data }) => {
  const sm = data?.summary; if (sm) store.set({ devicesTotal: sm.devices_total ?? null, pluginsTotal: sm.plugins_catalog ?? null, usersTotal: sm.users_total ?? null, usersPending: sm.users_pending ?? 0 });
});

window.addEventListener(AUTH_EVENT, () => {
  if (!(started || session.token)) return;
  session.clear();
  if (isQuiet()) { renderExpired(); return; }
  toast('Your session expired — please sign in again.', 'error'); renderLogin('Session expired.');
});
window.addEventListener(TWO_FACTOR_SETUP_EVENT, () => { session.clear(); started = false; renderSetupRequired(); });
window.addEventListener('unhandledrejection', (e) => console.error('[admin] unhandled rejection', e.reason));

installSelects();                                     // styled option lists for every <select class="select"> (the browser's own cannot be styled)

(async function boot() {
  if (!session.load()) { renderLogin(); return; }
  try { await whoAmI(); start(); } catch { session.clear(); renderLogin(); }
})();
