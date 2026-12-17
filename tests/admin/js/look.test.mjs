// look.js: the console asks the page's own <html data-look> which look the server picked (PAI-FE-011 phase 8).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { isQuiet } from '../../../src/pai/api/admin/static/js/look.js';

const doc = (look) => ({ documentElement: { dataset: look === undefined ? {} : { look } } });

test('quiet only when the server stamped data-look="quiet"', () => {
  assert.equal(isQuiet(doc('quiet')), true);
  assert.equal(isQuiet(doc('hud')), false);
  assert.equal(isQuiet(doc(undefined)), false);    // an old cached page without the attribute is the HUD
  assert.equal(isQuiet(undefined), false);          // no document (node): never throws
});
