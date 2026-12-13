import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';

import 'pai_shell.dart';

/// The app's top-level tabs, in navigation order.
///
/// The enum order IS the order of the navigation bar/rail and of the tab bodies (`PaiApp` keys its screens by this
/// type), so a tab is added, moved or renamed here and nowhere else. [test] stays last: it only exists in debug
/// builds, so every other tab keeps the same index in release and debug.
enum PaiTab {
  home('Home', Icons.home_outlined, Icons.home),
  chat('Assistant', Icons.forum_outlined, Icons.forum),
  tasks('Activity', Icons.checklist_rtl_outlined, Icons.checklist_rtl),
  agents('Agents', Icons.smart_toy_outlined, Icons.smart_toy),
  notes('Notes', Icons.sticky_note_2_outlined, Icons.sticky_note_2),
  devices('Devices', Icons.devices_other_outlined, Icons.devices_other),
  plugins('Capabilities', Icons.extension_outlined, Icons.extension),
  reminders('Automations', Icons.alarm_outlined, Icons.alarm),
  profile('Settings', Icons.person_outline, Icons.person),
  test('Test', Icons.bug_report_outlined, Icons.bug_report);

  const PaiTab(this.label, this.icon, this.selectedIcon);

  /// Text under the icon in the navigation bar and rail.
  final String label;
  final IconData icon;
  final IconData selectedIcon;

  /// The navigation entry for this tab.
  PaiDestination get destination => PaiDestination(icon: icon, selectedIcon: selectedIcon, label: label);

  /// The tabs this build shows, in order; the debug-only [test] tab is left out of release builds.
  static List<PaiTab> get visible => [
    for (final tab in values)
      if (tab != test || kDebugMode) tab,
  ];
}
