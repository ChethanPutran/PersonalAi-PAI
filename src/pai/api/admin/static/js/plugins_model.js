// Plugins view, pure helpers (no DOM; node-tested): which tile a plugin gets, how its version and platforms read, the
// summary line, and the per-user state of a built-in plugin for the detail page (quiet look, PAI-FE-011 phase 8).

/** Glyph paths for the plugin tiles (24 x 24, stroked like icons.js). Only the plugin view uses them. */
export const GLYPHS = {
  folder: ['M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z'],
  server: ['M4 4h16v7H4z', 'M4 13h16v7H4z', 'M8 7.5h.01', 'M8 16.5h.01'],
  terminal: ['M4 5h16v14H4z', 'm8 10 2 2-2 2', 'M13 14h3'],
  cpu: ['M7 7h10v10H7z', 'M10 10h4v4h-4z', 'M9 3v4M15 3v4M9 17v4M15 17v4M3 9h4M3 15h4M17 9h4M17 15h4'],
  git: ['M6 3v12', 'M18 9a3 3 0 1 0 0-6 3 3 0 0 0 0 6', 'M6 21a3 3 0 1 0 0-6 3 3 0 0 0 0 6', 'M18 9a9 9 0 0 1-9 9'],
  box: ['M3 8l9-5 9 5v8l-9 5-9-5z', 'M3 8l9 5 9-5', 'M12 13v8'],
  globe: ['M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18', 'M3 12h18', 'M12 3c2.5 2.5 3.5 5.5 3.5 9s-1 6.5-3.5 9c-2.5-2.5-3.5-5.5-3.5-9s1-6.5 3.5-9'],
  keyboard: ['M3 6h18v12H3z', 'M7 10h.01M11 10h.01M15 10h.01M7 14h10'],
  bell: ['M6 16v-5a6 6 0 1 1 12 0v5l2 2H4z', 'M10 20a2 2 0 0 0 4 0'],
  camera: ['M4 8h3l2-3h6l2 3h3v11H4z', 'M12 16.5a3 3 0 1 0 0-6 3 3 0 0 0 0 6'],
  pointer: ['M5 3l14 7-6 2-2 6z'],
  monitor: ['M3 4h18v12H3z', 'M8 20h8', 'M12 16v4'],
  phone: ['M7 3h10v18H7z', 'M11 18h2'],
  pin: ['M12 21s-7-6.5-7-12a7 7 0 1 1 14 0c0 5.5-7 12-7 12', 'M12 11.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5'],
  people: ['M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7', 'M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6', 'M16 4.5a3.5 3.5 0 0 1 0 6.5', 'M18 14c1.8.8 3 2.6 3 4.7'],
  note: ['M5 3h10l4 4v14H5z', 'M14 3v5h5', 'M9 13h6M9 17h4'],
  search: ['M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14', 'm20 20-4-4'],
  sparkle: ['M12 3l2 5.5L19.5 10 14 12l-2 5.5L10 12 4.5 10 10 8.5z'],
  info: ['M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18', 'M12 11v5', 'M12 8h.01'],
  puzzle: ['M9 4h6v3a2 2 0 1 0 4 0v-.5V10h-3a2 2 0 1 0 0 4h3v6H9v-3a2 2 0 1 0-4 0v3H4V10h3a2 2 0 1 0 0-4H4V4z'],
};

// [id prefix, glyph, tone]: the first prefix the plugin id starts with wins (most specific first).
const TILES = [
  ['files_server', 'server', 'blue'], ['files', 'folder', 'blue'], ['documents', 'note', 'blue'],
  ['shell', 'terminal', 'ink'], ['system', 'cpu', 'teal'], ['git', 'git', 'orange'], ['docker', 'box', 'sky'],
  ['browser', 'globe', 'violet'], ['input', 'keyboard', 'amber'], ['notification', 'bell', 'red'],
  ['agent', 'sparkle', 'violet'], ['camera', 'camera', 'teal'], ['computer_control', 'pointer', 'violet'],
  ['desktop', 'monitor', 'blue'], ['screen', 'monitor', 'teal'], ['phone', 'phone', 'green'],
  ['location', 'pin', 'green'], ['maps', 'pin', 'green'], ['contacts', 'people', 'green'],
  ['notes', 'note', 'orange'], ['web_search', 'search', 'blue'], ['device_info', 'info', 'gray'],
];

/** The tile of a plugin id: { glyph, tone } (a puzzle piece in grey for anything unknown). */
export function tileFor(id) {
  const key = String(id || '');
  const hit = TILES.find(([prefix]) => key.startsWith(prefix));
  return hit ? { glyph: hit[1], tone: hit[2] } : { glyph: 'puzzle', tone: 'gray' };
}

/** A backend (built-in) plugin: nothing to download and no platform of its own. */
export function isBuiltin(p) {
  return !p?.package_url && !(p?.platforms || []).length;
}

/** "1.2.6", or "built-in" for a backend plugin. */
export function versionLabel(p) {
  return isBuiltin(p) ? 'built-in' : (p?.version || '');
}

/** "linux, android", or "server" for a backend plugin. */
export function platformsLabel(p) {
  return isBuiltin(p) ? 'server' : (p?.platforms || []).join(', ');
}

/** "25 plugins · 3 installs" (the head's summary on the right). */
export function countsLine(plugins) {
  const list = plugins || [];
  const installs = list.reduce((n, p) => n + (Number(p.installations) || 0), 0);
  return `${list.length} plugin${list.length === 1 ? '' : 's'} · ${installs} install${installs === 1 ? '' : 's'}`;
}

/** Every user with this built-in plugin's switch: [{ id, email, enabled }], enabled ones first, then by e-mail. */
export function userStates(users, pluginId) {
  return (users || []).map((u) => ({
    id: u.id, email: u.email || u.id,
    enabled: Boolean((u.plugins || []).find((r) => r.plugin_id === pluginId)?.is_enabled),
  })).sort((a, b) => Number(b.enabled) - Number(a.enabled) || String(a.email).localeCompare(String(b.email)));
}

/** "2 of 6 enabled" for the Users card. */
export function enabledLine(states) {
  return `${states.filter((s) => s.enabled).length} of ${states.length} enabled`;
}

/** The admin policy switches of a plugin (PAI-PLG-017), in board order: [{ key, label, checked, disabled, hint }].
 * "Enabled for new users" applies to built-in plugins only (a device plugin needs an install on each device); a policy
 * the server has not answered yet (null) shows both switches off and disabled. */
export function policySwitches(policy, builtin) {
  const known = policy != null;
  return [
    { key: 'enabled_for_new_users', label: 'Enabled for new users', checked: Boolean(policy?.enabled_for_new_users),
      disabled: !known || !builtin,
      hint: builtin ? 'Accounts created from now on start with it on; existing accounts are not changed.'
        : 'Built-in plugins only: a device plugin needs an install on each device.' },
    { key: 'ask_each_use', label: 'Ask before each use', checked: Boolean(policy?.ask_each_use), disabled: !known,
      hint: 'Every use asks the person, for that run only; remembered approvals and schedules do not apply.' },
  ];
}
