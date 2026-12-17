// The terminal tab: password gate -> session + ticket -> WebSocket <-> xterm.js. Nothing typed or printed is stored here.
import { api, session, ApiError } from './api.js';
import { streamUrl, parseFrame, inputFrame, resizeFrame, closeFrame, openErrorText } from './terminal_client.js';

const $ = (id) => document.getElementById(id);
const params = new URLSearchParams(location.search);
const deviceId = params.get('device') || '';
const deviceName = params.get('name') || deviceId;

const form = $('gate'); const pass = $('password'); const errBox = $('gate-error'); const enableBtn = $('enable-btn');
const status = $('status'); const screen = $('screen'); const closeBtn = $('close-btn'); const reopenBtn = $('reopen-btn');
$('device-name').textContent = deviceName || 'device';
document.title = `Terminal — ${deviceName || 'device'}`;

let term = null; let fit = null; let ws = null; let sessionId = null; let ping = null; let ended = false;
// Quiet look only (the elements are hidden in the HUD): how long the session has run, and the screen's caption.
const sessionInfo = $('session-info'); const caption = $('term-caption');
let startedAt = 0; let clock = null;
function showSession() {
  if (!startedAt) { sessionInfo.textContent = ''; return; }
  const min = Math.floor((Date.now() - startedAt) / 60000);
  sessionInfo.textContent = `Session ${min} min · ends after 15 min without input`;
}
function showCaption() { caption.textContent = term ? `${deviceName || 'device'} · ${term.cols}×${term.rows}` : ''; }

function showError(text, canEnable = false) {
  errBox.textContent = text; errBox.classList.remove('hidden');
  enableBtn.classList.toggle('hidden', !canEnable);
}
function setStatus(text, cls) { status.textContent = text; status.className = `chip ${cls || ''}`; }

function begin() {
  form.classList.add('hidden'); screen.classList.remove('hidden'); reopenBtn.classList.add('hidden'); closeBtn.classList.remove('hidden');
  if (term) term.dispose();
  term = new window.Terminal({ cursorBlink: true, fontFamily: '"JetBrains Mono", monospace', fontSize: Math.round(parseFloat(getComputedStyle(document.documentElement).fontSize)), scrollback: 5000, theme: { background: '#05090f' } });
  fit = new window.FitAddon.FitAddon();
  term.loadAddon(fit);
  screen.replaceChildren();
  term.open(screen); fit.fit(); term.focus();
  showCaption();
}

async function connect(password) {
  errBox.classList.add('hidden');
  let made;
  try {
    made = await api('POST', '/terminal/sessions', { body: { device_id: deviceId, password } });
  } catch (e) {
    const off = e instanceof ApiError && e.status === 403 && /turned off/i.test(e.message);
    showError(e instanceof ApiError ? openErrorText(e.status, e.message) : 'Cannot reach the server.', off);
    return;
  }
  pass.value = '';
  sessionId = made.session_id; ended = false;
  begin();
  setStatus('Connecting…', 'warn');
  ws = new WebSocket(streamUrl(location, sessionId, made.ticket, term.cols, term.rows));
  ws.onopen = () => { ping = setInterval(() => ws.readyState === 1 && ws.send(JSON.stringify({ type: 'ping' })), 30000); };
  ws.onmessage = (ev) => {
    const f = parseFrame(ev.data);
    if (!f) return;
    if (f.type === 'ready') { setStatus('Connected', 'ok'); startedAt = Date.now(); showSession(); clearInterval(clock); clock = setInterval(showSession, 30000); }
    else if (f.type === 'output') term.write(f.bytes);
    else if (f.type === 'exit') finish(f.reason);
  };
  ws.onclose = () => finish('The connection closed.');
  term.onData((d) => ws && ws.readyState === 1 && ws.send(inputFrame(d)));
  term.onResize(({ cols, rows }) => { showCaption(); if (ws && ws.readyState === 1) ws.send(resizeFrame(cols, rows)); });
}

function finish(reason) {
  if (ended) return;
  ended = true; clearInterval(ping); clearInterval(clock); startedAt = 0; showSession();
  setStatus('Closed', 'bad');
  if (term) term.write(`\r\n\x1b[2m[${reason}]\x1b[0m\r\n`);
  closeBtn.classList.add('hidden'); reopenBtn.classList.remove('hidden');
}

form.addEventListener('submit', (e) => { e.preventDefault(); if (pass.value) connect(pass.value); });
closeBtn.addEventListener('click', () => { if (ws && ws.readyState === 1) ws.send(closeFrame()); });
reopenBtn.addEventListener('click', () => { screen.classList.add('hidden'); form.classList.remove('hidden'); setStatus('Not connected', ''); pass.focus(); });
enableBtn.addEventListener('click', async () => {
  try {
    await api('PUT', `/devices/${encodeURIComponent(deviceId)}/terminal-access`, { body: { allow_terminal: true } });
    errBox.classList.add('hidden'); enableBtn.classList.add('hidden');
    errBox.textContent = ''; pass.focus();
  } catch (e) { showError(e instanceof ApiError ? e.message : 'Cannot reach the server.'); }
});
window.addEventListener('resize', () => { if (fit && !ended) fit.fit(); });
window.addEventListener('beforeunload', () => { if (ws && ws.readyState === 1) ws.close(); });

if (!deviceId) showError('No device was given.');
else if (!session.token) showError('You are signed out: sign in to the admin panel, then open the terminal again.');
else pass.focus();
