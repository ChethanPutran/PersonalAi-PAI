// The plugin's coloured tile (quiet look, PAI-FE-011 phase 8): the Plugins list, the plugin page and the Plugin Lab head.
import { h, s } from './dom.js';
import { GLYPHS, tileFor } from './plugins_model.js';

/** A .q-mark tile with the plugin family's glyph; size '' (32 px), 'sm' (26 px) or 'xs' (22 px). */
export function pluginMark(id, size = '') {
  const t = tileFor(id);
  const svg = s('svg', { viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': 2, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' },
    GLYPHS[t.glyph].map((d) => s('path', { d })));
  return h('span', { class: `q-mark ${size} tone-${t.tone}`.trim(), 'aria-hidden': 'true' }, svg);
}
