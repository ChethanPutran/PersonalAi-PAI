// Admin Skills page: how failures and the totals of people's own skills are worded.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { failureText, mostlyFails, ownText } from '../../../src/pai/api/admin/static/js/skills_model.js';

test('failures are a share of the runs that ended', () => {
  assert.equal(failureText({ runs: 12, completed: 7, failed: 3 }), '3 of 10 failed (30%)');
  assert.equal(failureText({ runs: 2, completed: 0, failed: 0 }), '—');
});

test('a skill is pointed at only after 3 ended runs with more failures than successes', () => {
  assert.deepEqual([[0, 2], [1, 2], [2, 2]].map(([completed, failed]) => mostlyFails({ completed, failed })), [false, true, false]);
});

test('own skills are totals', () => {
  assert.equal(ownText({ own_skills: 0, own: { runs: 0 } }), 'Nobody has written a skill yet.');
  assert.equal(ownText({ own_skills: 2, own: { users: 1, runs: 4, completed: 3, failed: 1 } }), '2 skills, 4 runs by 1 user. 1 of 4 failed (25%).');
  assert.equal(ownText({ own_skills: 1, own: { users: 0, runs: 0, completed: 0, failed: 0 } }), '1 skill, 0 runs by 0 users.');
});
