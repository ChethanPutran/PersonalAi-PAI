import test from 'node:test';
import assert from 'node:assert/strict';
import { summarizeEvent, classifyEvent, matchesFilter } from '../../../src/pai/api/admin/static/js/state.js';

test('device, plugin, user and audit events are summarised with their ids', () => {
  assert.match(summarizeEvent('device.connected', { device_id: 'abcdef1234567890', user_id: 'u1234567890' }), /device abcdef12.*user u1234567/);
  assert.match(summarizeEvent('plugin.operation', { operation: { plugin_id: 'files_server', kind: 'install', status: 'failed', error_message: 'nope' } }), /plugin files_server.*install failed.*error: nope/);
  assert.match(summarizeEvent('user.login_failed', { reason: 'wrong password', user_id: 'u1' }), /wrong password/);
  assert.match(summarizeEvent('user.registered', { email_domain: 'x.org' }), /@x\.org/);
  assert.match(summarizeEvent('audit.authorization_denied', { capability: 'shell.exec', allowed: false, reason: 'blocked' }), /shell\.exec.*denied.*blocked/);
});

test('task and dag summaries are unchanged', () => {
  assert.equal(summarizeEvent('task.started', { task_id: 'abcdefghij', capability: 'chat.reply', status: 'running' }), 'abcdefgh · chat.reply · running');
});

test('failures are red and the family filter works', () => {
  assert.equal(classifyEvent('audit.terminal_denied'), 'bad');
  assert.equal(classifyEvent('device.disconnected'), 'bad');
  assert.equal(classifyEvent('device.connected'), '');
  assert.equal(matchesFilter({ event: 'device.connected', data: {} }, { kinds: new Set(['device']) }), true);
  assert.equal(matchesFilter({ event: 'device.connected', data: {} }, { kinds: new Set(['task']) }), false);
});
