// plugins_model.js: the Plugins view's tiles, labels and the built-in plugin's per-user states (PAI-FE-011 phase 8).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { GLYPHS, tileFor, isBuiltin, versionLabel, platformsLabel, countsLine, userStates, enabledLine } from '../../../src/pai/api/admin/static/js/plugins_model.js';

test('each plugin family gets its own tile, the most specific prefix first', () => {
  assert.deepEqual(tileFor('files'), { glyph: 'folder', tone: 'blue' });
  assert.deepEqual(tileFor('files_android'), { glyph: 'folder', tone: 'blue' });
  assert.deepEqual(tileFor('files_server'), { glyph: 'server', tone: 'blue' });
  assert.deepEqual(tileFor('shell_server'), { glyph: 'terminal', tone: 'ink' });
  assert.deepEqual(tileFor('docker_server'), { glyph: 'box', tone: 'sky' });
  assert.deepEqual(tileFor('computer_control_linux'), { glyph: 'pointer', tone: 'violet' });
  assert.deepEqual(tileFor('something_new'), { glyph: 'puzzle', tone: 'gray' });
  assert.deepEqual(tileFor(undefined), { glyph: 'puzzle', tone: 'gray' });
});

test('every tile names a glyph that exists', () => {
  for (const id of ['files', 'files_server', 'shell', 'system_server', 'git_server', 'docker_server', 'browser_linux', 'input', 'notification',
    'agent', 'camera_linux', 'computer_control_android', 'desktop', 'screen', 'phone', 'location', 'maps', 'contacts', 'notes', 'web_search',
    'device_info', 'documents', 'unknown']) {
    assert.ok(GLYPHS[tileFor(id).glyph], id);
  }
});

test('a backend plugin reads as built-in on the server', () => {
  const builtin = { id: 'web_search', version: '1.0.0', package_url: null, platforms: [] };
  const device = { id: 'files', version: '1.2.6', package_url: '/x.tar.gz', platforms: ['linux', 'android'] };
  assert.equal(isBuiltin(builtin), true);
  assert.equal(isBuiltin(device), false);
  assert.equal(versionLabel(builtin), 'built-in');
  assert.equal(versionLabel(device), '1.2.6');
  assert.equal(platformsLabel(builtin), 'server');
  assert.equal(platformsLabel(device), 'linux, android');
});

test('the summary counts plugins and installs, singular when one', () => {
  assert.equal(countsLine([{ installations: 2 }, { installations: 1 }, {}]), '3 plugins · 3 installs');
  assert.equal(countsLine([{ installations: 1 }]), '1 plugin · 1 install');
  assert.equal(countsLine(undefined), '0 plugins · 0 installs');
});

test('per-user states: enabled first, then by e-mail; a user without a record is off', () => {
  const users = [
    { id: 'u1', email: 'zed@example.com', plugins: [{ plugin_id: 'web_search', is_enabled: true }] },
    { id: 'u2', email: 'amy@example.com', plugins: [] },
    { id: 'u3', email: 'bob@example.com', plugins: [{ plugin_id: 'web_search', is_enabled: false }, { plugin_id: 'maps', is_enabled: true }] },
    { id: 'u4', email: 'cat@example.com', plugins: [{ plugin_id: 'web_search', is_enabled: true }] },
  ];
  const s = userStates(users, 'web_search');
  assert.deepEqual(s.map((x) => [x.email, x.enabled]), [['cat@example.com', true], ['zed@example.com', true], ['amy@example.com', false], ['bob@example.com', false]]);
  assert.equal(enabledLine(s), '2 of 4 enabled');
  assert.deepEqual(userStates(undefined, 'x'), []);
});

test('policySwitches: board order, built-in only for new users, disabled until loaded', async () => {
  const { policySwitches } = await import('../../../src/pai/api/admin/static/js/plugins_model.js');
  const on = policySwitches({ enabled_for_new_users: true, ask_each_use: false }, true);
  assert.deepEqual(on.map((s) => [s.key, s.checked, s.disabled]), [['enabled_for_new_users', true, false], ['ask_each_use', false, false]]);
  const device = policySwitches({ enabled_for_new_users: false, ask_each_use: true }, false);
  assert.equal(device[0].disabled, true);
  assert.equal(device[1].checked, true);
  assert.ok(policySwitches(null, true).every((s) => s.disabled && !s.checked));
});
