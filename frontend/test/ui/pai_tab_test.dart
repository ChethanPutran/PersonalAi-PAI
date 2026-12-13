import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';

void main() {
  test('tabs keep the order the navigation had before the enum existed', () {
    expect(PaiTab.values.map((t) => t.name), [
      'chat',
      'tasks',
      'agents',
      'notes',
      'plugins',
      'reminders',
      'profile',
      'test',
    ]);
  });

  test('the debug-only Test tab is last, so no other tab changes index between release and debug', () {
    expect(PaiTab.values.last, PaiTab.test);
    expect(PaiTab.visible.take(PaiTab.values.length - 1), PaiTab.values.take(PaiTab.values.length - 1));
  });

  test('a notification tap lands on the Automations tab (index 5, as before)', () {
    expect(PaiTab.reminders.index, 5);
    expect(PaiTab.visible[PaiTab.reminders.index], PaiTab.reminders);
  });

  test('labels follow the product names where the screen already matches, and are unique', () {
    expect(PaiTab.chat.label, 'Assistant');
    expect(PaiTab.reminders.label, 'Automations');
    expect(PaiTab.profile.label, 'Settings');
    final labels = PaiTab.values.map((t) => t.label).toList();
    expect(labels.toSet().length, labels.length);
  });

  test('the navigation entry carries the tab label and icons', () {
    for (final tab in PaiTab.values) {
      final destination = tab.destination;
      expect(destination.label, tab.label);
      expect(destination.icon, tab.icon);
      expect(destination.selectedIcon, tab.selectedIcon);
    }
  });
}
