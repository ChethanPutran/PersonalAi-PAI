import test from 'node:test';
import assert from 'node:assert/strict';
import {
  isOpen, alertTone, stateLabel, resolvedHow, deliveryLabel, thresholdText, parseThreshold, recentAlerts, openCount,
} from '../../../src/pai/api/admin/static/js/alerts_model.js';

const a = (over = {}) => ({ id: 'x', state: 'firing', severity: 'warning', last_seen_at: '2026-12-17T10:00:00+00:00', ...over });

test('open states', () => {
  assert.equal(isOpen(a()), true);
  assert.equal(isOpen(a({ state: 'acknowledged' })), true);
  assert.equal(isOpen(a({ state: 'resolved' })), false);
  assert.equal(isOpen(null), false);
});

test('tone follows severity until resolved', () => {
  assert.equal(alertTone(a({ severity: 'critical' })), 'danger');
  assert.equal(alertTone(a({ severity: 'warning' })), 'warn');
  assert.equal(alertTone(a({ severity: 'info' })), 'info');
  assert.equal(alertTone(a({ state: 'resolved', severity: 'critical' })), 'ok');
});

test('state words and how an alert closed', () => {
  assert.equal(stateLabel('firing'), 'Firing');
  assert.equal(stateLabel('acknowledged'), 'Acknowledged');
  assert.equal(stateLabel('resolved'), 'Resolved');
  assert.equal(resolvedHow(a()), '');
  assert.equal(resolvedHow(a({ state: 'resolved', resolved_by: 'auto' })), 'cleared by itself');
  assert.equal(resolvedHow(a({ state: 'resolved', resolved_by: 'rule_off' })), 'rule switched off');
  assert.equal(resolvedHow(a({ state: 'resolved', resolved_by: 'u-1' })), 'resolved by an admin');
});

test('delivery label', () => {
  assert.equal(deliveryLabel({ notify: true }), 'In panel + bell');
  assert.equal(deliveryLabel({ notify: false }), 'In panel');
});

test('threshold text by unit', () => {
  assert.equal(thresholdText(10, 'minutes'), '10 minutes');
  assert.equal(thresholdText(80, 'percent'), '80%');
  assert.equal(thresholdText(500.0, 'ms'), '500 ms');
  assert.equal(thresholdText(12.345, 'ms'), '12.35 ms');
  assert.equal(thresholdText(0, 'none'), '');
});

test('threshold parsing mirrors the server limits', () => {
  assert.deepEqual(parseThreshold('15', 'minutes'), { value: 15 });
  assert.deepEqual(parseThreshold(' 2.5 ', 'ms'), { value: 2.5 });
  assert.ok(parseThreshold('', 'minutes').error);
  assert.ok(parseThreshold('abc', 'minutes').error);
  assert.ok(parseThreshold('-1', 'minutes').error);
  assert.ok(parseThreshold('101', 'percent').error);
  assert.deepEqual(parseThreshold('100', 'percent'), { value: 100 });
  assert.ok(parseThreshold('2000000', 'ms').error);
});

test('recent list filters and sorts newest first', () => {
  const items = [
    a({ id: 'old', last_seen_at: '2026-12-15T10:00:00+00:00' }),
    a({ id: 'done', state: 'resolved', last_seen_at: '2026-12-17T11:00:00+00:00' }),
    a({ id: 'new', state: 'acknowledged', last_seen_at: '2026-12-16T10:00:00+00:00' }),
  ];
  assert.deepEqual(recentAlerts(items, 'open').map((x) => x.id), ['new', 'old']);
  assert.deepEqual(recentAlerts(items, 'all').map((x) => x.id), ['done', 'new', 'old']);
  assert.deepEqual(recentAlerts(null), []);
  assert.equal(openCount(items), 2);
});
