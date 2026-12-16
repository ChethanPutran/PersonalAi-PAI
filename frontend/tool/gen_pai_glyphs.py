"""Generate lib/ui/widgets/pai/pai_glyphs.dart from the reviewed mockups' SVG icons (exact paths).

Run from frontend/: python3 tool/gen_pai_glyphs.py lib/ui/widgets/pai/pai_glyphs.dart
To add an icon, add its name and the mockup's SVG to ICONS and run it again.
"""
import re, sys
ICONS = {
 'home': ('Home', '<path d="M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6h-6v6H4a1 1 0 0 1-1-1z"/>'),
 'assistant': ('Assistant (speech bubble)', '<path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"/>'),
 'activity': ('Activity (pulse)', '<path d="M3 12h4l3-8 4 16 3-8h4"/>'),
 'agents': ('Agents (sparkle)', '<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/>'),
 'clock': ('Automations, time', '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>'),
 'eye': ('Watches', '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>'),
 'note': ('Notes (page with lines)', '<path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5M9 13h7M9 17h5"/>'),
 'file': ('A file', '<path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5"/>'),
 'folder': ('Documents', '<path d="M3 6.5A1.5 1.5 0 0 1 4.5 5H9l2 2h8.5A1.5 1.5 0 0 1 21 8.5v9a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5z"/>'),
 'transfers': ('Transfers (up/down arrows)', '<path d="M7 20V5M3 9l4-4 4 4M17 4v15M13 15l4 4 4-4"/>'),
 'laptop': ('Devices, a computer', '<rect x="4" y="5" width="16" height="11" rx="1.5"/><path d="M2 19h20"/>'),
 'phone': ('A phone', '<rect x="7" y="2.5" width="10" height="19" rx="2.5"/><path d="M11 18.5h2"/>'),
 'server': ('A server', '<rect x="4" y="4" width="16" height="7" rx="1.5"/><rect x="4" y="13" width="16" height="7" rx="1.5"/><path d="M8 7.5h.01M8 16.5h.01"/>'),
 'capabilities': ('Capabilities (grid)', '<rect x="4" y="4" width="7" height="7" rx="1.5"/><rect x="13" y="4" width="7" height="7" rx="1.5"/><rect x="4" y="13" width="7" height="7" rx="1.5"/><rect x="13" y="13" width="7" height="7" rx="1.5"/>'),
 'flask': ('Developer test', '<path d="M9 3h6M10 3v6L4.5 18.5A1.6 1.6 0 0 0 6 21h12a1.6 1.6 0 0 0 1.5-2.5L14 9V3"/><path d="M7 15h10"/>'),
 'help': ('Help', '<circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 0 1 4.8 1c0 1.7-2.3 2-2.3 3.5M12 17h.01"/>'),
 'search': ('Search', '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>'),
 'chevronRight': ('Disclosure', '<path d="m9 6 6 6-6 6"/>'),
 'chevronLeft': ('Back', '<path d="m15 6-6 6 6 6"/>'),
 'back': ('Back (phone large)', '<path d="m15 5-7 7 7 7"/>'),
 'chevronDown': ('Menu, expand', '<path d="m6 9 6 6 6-6"/>'),
 'chevronUp': ('Collapse', '<path d="m6 15 6-6 6 6"/>'),
 'chevronUpDown': ('Pop-up menu', '<path d="m8 10 4-4 4 4M8 14l4 4 4-4"/>'),
 'more': ('More (three dots)', '<circle cx="5" cy="12" r="1.3"/><circle cx="12" cy="12" r="1.3"/><circle cx="19" cy="12" r="1.3"/>'),
 'plus': ('New, add', '<path d="M12 5v14M5 12h14"/>'),
 'close': ('Close', '<path d="M6 6l12 12M18 6 6 18"/>'),
 'check': ('Done', '<path d="m5 12 5 5 9-10"/>'),
 'bookmark': ('Saved prompts', '<path d="M7 3h10v18l-5-4-5 4z"/>'),
 'bell': ('Notifications', '<path d="M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15z"/><path d="M10 20.5a2 2 0 0 0 4 0"/>'),
 'attach': ('Attach a file', '<path d="M20 11.5 12.5 19a5 5 0 0 1-7-7l8-8a3.5 3.5 0 0 1 5 5l-8 8a2 2 0 0 1-3-3l7-7"/>'),
 'mic': ('Speak', '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>'),
 'send': ('Send (arrow up)', '<path d="M12 19V5M6 11l6-6 6 6"/>'),
 'arrowDown': ('Jump to newest', '<path d="M12 5v14M6 13l6 6 6-6"/>'),
 'arrowUpRight': ('Use a prompt', '<path d="M7 17 17 7M8 7h9v9"/>'),
 'shield': ('Permission', '<path d="M12 3 4 6v6c0 4.5 3.4 8 8 9 4.6-1 8-4.5 8-9V6z"/>'),
 'shieldAlert': ('Needs approval', '<path d="M12 3 4 6v6c0 4.5 3.4 8 8 9 4.6-1 8-4.5 8-9V6z"/><path d="M12 8v5M12 16h.01"/>'),
 'camera': ('Camera', '<path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13" r="3.5"/>'),
 'sync': ('Sync', '<path d="M4 12a8 8 0 0 1 14-5.3L20 9M20 4v5h-5M20 12a8 8 0 0 1-14 5.3L4 15M4 20v-5h5"/>'),
 'refresh': ('Retry, refresh', '<path d="M20 12a8 8 0 1 1-2.3-5.7L20 8.5M20 3.5v5h-5"/>'),
 'pin': ('A place', '<path d="M12 21s-7-6.2-7-12a7 7 0 0 1 14 0c0 5.8-7 12-7 12z"/><circle cx="12" cy="9" r="2.5"/>'),
 'terminal': ('Terminal', '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3M13 15h4"/>'),
 'image': ('A picture', '<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="9" cy="10" r="1.6"/><path d="m21 16-5-5-9 8"/>'),
 'menu': ('Menu, the list of conversations', '<path d="M4 6h16M4 12h16M4 18h10"/>'),
 'edit': ('Edit', '<path d="M12 20h8M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/>'),
 'upload': ('Upload', '<path d="M12 16V4M7 9l5-5 5 5M5 20h14"/>'),
 'lock': ('Locked', '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>'),
 'info': ('Information', '<circle cx="12" cy="12" r="9"/><path d="M12 7.5v5.5M12 16.5h.01"/>'),
 'error': ('Error', '<circle cx="12" cy="12" r="9"/><path d="M12 8v5M12 16h.01"/>'),
 'warning': ('Warning', '<path d="M12 4 2.5 20h19z"/><path d="M12 10v4M12 17h.01"/>'),
 'wifiOff': ('Offline', '<path d="M2 8.5a15 15 0 0 1 20 0M5.5 12a10 10 0 0 1 13 0M9 15.5a5 5 0 0 1 6 0M12 19h.01"/>'),
 'play': ('Run', '<path d="M8 5v14l11-7z"/>'),
 'chart': ('Usage', '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>'),
 'signOut': ('Sign out (arrow leaving)', '<path d="M15 4h4v16h-4M10 8l-4 4 4 4M6 12h10"/>'),
 'mail': ('E-mail', '<path d="M4 6h16v12H4z"/><path d="m4 7 8 6 8-6"/>'),
 'trash': ('Delete', '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6"/>'),
 'copy': ('Copy', '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"/>'),
 'cloud': ('Cloud server', '<path d="M7 18a4.5 4.5 0 0 1-.6-9A6 6 0 0 1 18 10a4 4 0 0 1-.5 8z"/>'),
 'waveform': ('Voice', '<path d="M4 10v4M8 7v10M12 4v16M16 7v10M20 10v4"/>'),
 'scan': ('Scan a QR code', '<path d="M4 8V5a1 1 0 0 1 1-1h3M16 4h3a1 1 0 0 1 1 1v3M20 16v3a1 1 0 0 1-1 1h-3M8 20H5a1 1 0 0 1-1-1v-3M4 12h16"/>'),
 'stop': ('Stop', '<rect x="6" y="6" width="12" height="12" rx="1.5"/>'),
}
BRAND = ('<circle cx="12" cy="12" r="7.5"/>', '<circle cx="12" cy="12" r="2.5"/>')

def num(v):
    f = float(v); return str(int(f)) if f == int(f) else str(f)

def to_path(svg):
    out = []
    for tag, attrs in re.findall(r'<(\w+)([^>]*)/>', svg):
        a = dict(re.findall(r'(\w+)="([^"]*)"', attrs))
        if tag == 'path': out.append(a['d'])
        elif tag == 'circle':
            cx, cy, r = (float(a[k]) for k in ('cx', 'cy', 'r'))
            out.append(f'M{num(cx-r)} {num(cy)}a{num(r)} {num(r)} 0 1 0 {num(2*r)} 0a{num(r)} {num(r)} 0 1 0 {num(-2*r)} 0z')
        elif tag == 'rect':
            x, y, w, h = (float(a[k]) for k in ('x', 'y', 'width', 'height')); rx = float(a.get('rx', 0))
            if not rx: out.append(f'M{num(x)} {num(y)}h{num(w)}v{num(h)}h{num(-w)}z')
            else: out.append(f'M{num(x+rx)} {num(y)}h{num(w-2*rx)}a{num(rx)} {num(rx)} 0 0 1 {num(rx)} {num(rx)}v{num(h-2*rx)}a{num(rx)} {num(rx)} 0 0 1 {num(-rx)} {num(rx)}h{num(-(w-2*rx))}a{num(rx)} {num(rx)} 0 0 1 {num(-rx)} {num(-rx)}v{num(-(h-2*rx))}a{num(rx)} {num(rx)} 0 0 1 {num(rx)} {num(-rx)}z')
        else: raise SystemExit(f'unsupported {tag}')
    return ''.join(out)

lines = ['// GENERATED from the reviewed mockups (design PAI-FE-011) by tool/gen_pai_glyphs.py; the paths are',
 '// the mockups\' own. Add an icon there and run the script again; do not edit a path by hand.', '',
 "import 'pai_icons.dart';", '', '/// The quiet look\'s line icons (24 x 24 grid, stroked).', 'abstract final class PaiGlyphs {']
for name, (doc, svg) in ICONS.items():
    lines.append(f'  /// {doc}.')
    lines.append(f"  static const {name} = PaiGlyph('{to_path(svg)}');")
lines.append('  /// The PAI mark: a ring with a filled centre.')
lines.append(f"  static const brand = PaiGlyph('{to_path(BRAND[0])}', fill: '{to_path(BRAND[1])}');")
lines.append('')
lines.append('  /// Every glyph by name (tests parse them all).')
lines.append('  static const all = <String, PaiGlyph>{')
for name in ICONS: lines.append(f"    '{name}': {name},")
lines.append("    'brand': brand,")
lines.append('  };')
lines.append('}')
open(sys.argv[1], 'w').write('\n'.join(lines) + '\n')
print(len(ICONS) + 1, 'glyphs')
