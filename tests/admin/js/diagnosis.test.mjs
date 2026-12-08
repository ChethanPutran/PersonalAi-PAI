import test from 'node:test';
import assert from 'node:assert/strict';
import { diagnosisRows, confidenceLabel } from '../../../src/pai/api/admin/static/js/diagnosis.js';

test('a high-confidence cause shows its message, hint, evidence and path', () => {
  const r = diagnosisRows({ failure_id: 'task:t1', confidence: 'high', unknown: false, summary: 'The device was offline. Open the app.',
    root_cause: { code: 'device_offline', message: 'The device was offline.', hint: 'Open the app.', path: ['task:t0', 'task:t1'] },
    evidence: ['task:t0 failed with: not connected'], alternatives: [{ code: 'nothing_ran', message: 'm', strength: 'circumstantial', evidence: ['x'] }], also_failed: ['task:t9'] });
  assert.equal(r.tone, 'ok'); assert.equal(r.cause, 'device_offline'); assert.equal(r.hint, 'Open the app.');
  assert.deepEqual(r.path, ['task:t0', 'task:t1']); assert.equal(r.alternatives[0].strength, 'circumstantial'); assert.deepEqual(r.alsoFailed, ['task:t9']);
});
test('unknown is muted and never invents a cause', () => {
  const r = diagnosisRows({ unknown: true, confidence: 'unknown', root_cause: null, summary: 'The trace does not contain enough to say why this failed.', evidence: ['e'], alternatives: [] });
  assert.equal(r.tone, 'muted'); assert.equal(r.cause, null); assert.equal(r.hint, ''); assert.match(r.confidence, /^Unknown/);
});
test('medium and low are warnings; missing input is handled', () => {
  assert.equal(diagnosisRows({ confidence: 'medium', root_cause: { code: 'x', message: 'm' } }).tone, 'warn');
  assert.equal(diagnosisRows(null).headline, 'No diagnosis');
  assert.equal(confidenceLabel('weird'), 'weird');
});
