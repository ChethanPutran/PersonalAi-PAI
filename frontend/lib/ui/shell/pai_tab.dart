import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';

import '../widgets/pai/pai_glyphs.dart';
import '../widgets/pai/pai_icons.dart';
import '../widgets/pai/pai_list.dart';
import 'pai_shell.dart';

/// Where a tab is reached from in the quiet look's navigation.
enum PaiTabPlace {
  /// Listed in the desktop sidebar (and in the phone's tab bar or More page).
  sidebar,

  /// Reached from the account row at the bottom of the sidebar and the account card on the phone's More page.
  account,
}

/// The app's top-level tabs, in navigation order (the reviewed mockups' sidebar, design PAI-FE-011).
///
/// The enum order IS the order of the navigation and of the tab bodies (`PaiApp` keys its screens by this type), so
/// a tab is added, moved or renamed here and nowhere else. Code refers to a tab by name (`PaiTab.reminders.index`),
/// never by a number. [test] stays last: it only exists in debug builds, so every other tab keeps the same index in
/// release and debug.
enum PaiTab {
  home('Home', Icons.home_outlined, Icons.home, PaiGlyphs.home, PaiTileColors.blue, phonePrimary: true),
  chat('Assistant', Icons.forum_outlined, Icons.forum, PaiGlyphs.assistant, PaiTileColors.blue, phonePrimary: true),
  tasks(
    'Activity',
    Icons.checklist_rtl_outlined,
    Icons.checklist_rtl,
    PaiGlyphs.activity,
    PaiTileColors.blue,
    phonePrimary: true,
  ),
  todo('To-do', Icons.check_circle_outline, Icons.check_circle, PaiGlyphs.check, PaiTileColors.indigo),
  agents(
    'Agents',
    Icons.smart_toy_outlined,
    Icons.smart_toy,
    PaiGlyphs.agents,
    PaiTileColors.purple,
    group: 'Automate',
  ),
  reminders('Automations', Icons.alarm_outlined, Icons.alarm, PaiGlyphs.clock, PaiTileColors.orange, group: 'Automate'),
  skills(
    'Skills',
    Icons.playlist_play_outlined,
    Icons.playlist_play,
    PaiGlyphs.play,
    PaiTileColors.green,
    group: 'Automate',
  ),
  watches('Watches', Icons.visibility_outlined, Icons.visibility, PaiGlyphs.eye, PaiTileColors.teal, group: 'Automate'),
  notes('Notes', Icons.sticky_note_2_outlined, Icons.sticky_note_2, PaiGlyphs.note, Color(0xFFCA8A04), group: 'Files'),
  documents('Documents', Icons.folder_outlined, Icons.folder, PaiGlyphs.folder, PaiTileColors.blue, group: 'Files'),
  transfers(
    'Transfers',
    Icons.swap_vert_outlined,
    Icons.swap_vert,
    PaiGlyphs.transfers,
    PaiTileColors.green,
    group: 'Files',
  ),
  devices(
    'Devices',
    Icons.devices_other_outlined,
    Icons.devices_other,
    PaiGlyphs.laptop,
    PaiTileColors.grey,
    phonePrimary: true,
    group: 'Manage',
  ),
  plugins(
    'Capabilities',
    Icons.extension_outlined,
    Icons.extension,
    PaiGlyphs.capabilities,
    PaiTileColors.pink,
    group: 'Manage',
  ),
  profile(
    'Settings',
    Icons.person_outline,
    Icons.person,
    PaiGlyphs.edit,
    PaiTileColors.purple,
    place: PaiTabPlace.account,
  ),
  test('Test', Icons.bug_report_outlined, Icons.bug_report, PaiGlyphs.flask, PaiTileColors.grey, group: 'Developer');

  /// [phonePrimary] tabs get their own slot in the phone's tab bar; the others are listed on its More page.
  const PaiTab(
    this.label,
    this.icon,
    this.selectedIcon,
    this.glyph,
    this.tileColor, {
    this.phonePrimary = false,
    this.group,
    this.place = PaiTabPlace.sidebar,
  });

  /// Text of the navigation entry.
  final String label;

  /// Icons of the HUD look's navigation.
  final IconData icon;
  final IconData selectedIcon;

  /// Line icon of the quiet look's navigation, and its tile colour on the phone's More page.
  final PaiGlyph glyph;
  final Color tileColor;
  final bool phonePrimary;

  /// Heading the sidebar lists this tab under; `null` = the top group, without a heading.
  final String? group;
  final PaiTabPlace place;

  /// The navigation entry for this tab.
  PaiDestination get destination => PaiDestination(
    icon: icon,
    selectedIcon: selectedIcon,
    label: label,
    primaryOnPhone: phonePrimary,
    group: group,
    glyph: glyph,
    tileColor: tileColor,
    isAccount: place == PaiTabPlace.account,
  );

  /// The tabs this build shows, in order; the debug-only [test] tab is left out of release builds.
  static List<PaiTab> get visible => [
    for (final tab in values)
      if (tab != test || kDebugMode) tab,
  ];
}
