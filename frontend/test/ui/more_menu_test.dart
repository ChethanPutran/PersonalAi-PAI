import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';

/// A shell over the real tab list, remembering what [PaiShell.onSelect] was asked for.
class _Host extends StatefulWidget {
  const _Host({required this.selected});
  final List<int> selected;

  @override
  State<_Host> createState() => _HostState();
}

class _HostState extends State<_Host> {
  int index = 0;

  @override
  Widget build(BuildContext context) {
    final tabs = PaiTab.visible;
    return MaterialApp(
      theme: ThemeData.dark(),
      home: PaiShell(
        index: index,
        onSelect: (i) {
          widget.selected.add(i);
          setState(() => index = i);
        },
        onSignOut: () {},
        animateBackground: false,
        destinations: [for (final t in tabs) t.destination],
        body: Scaffold(body: Center(child: Text('tab: ${tabs[index].label}'))),
      ),
    );
  }
}

Future<List<int>> _pump(WidgetTester t, Size size) async {
  t.view.physicalSize = size;
  t.view.devicePixelRatio = 1;
  addTearDown(t.view.reset);
  final selected = <int>[];
  await t.pumpWidget(_Host(selected: selected));
  await t.pump();
  return selected;
}

void main() {
  const phone = Size(400, 800);
  const desktop = Size(1400, 900);

  test('the phone bar has the daily tabs; the rest are behind More', () {
    final primary = [for (final t in PaiTab.visible) if (t.phonePrimary) t];
    expect(primary, [PaiTab.home, PaiTab.chat, PaiTab.tasks, PaiTab.devices]);
    expect(primary.length + 1, lessThanOrEqualTo(5), reason: 'a Material bar holds 3 to 5, More included');
  });

  testWidgets('phone: four tabs plus More, not nine', (t) async {
    await _pump(t, phone);
    expect(find.descendant(of: find.byType(NavigationBar), matching: find.byType(NavigationDestination)), findsNWidgets(5));
    expect(find.byKey(const Key('nav-more')), findsOneWidget);
    expect(find.text('Capabilities'), findsNothing); // not in the bar
  });

  testWidgets('phone: More lists the other tabs and selecting one opens it by its real index', (t) async {
    final selected = await _pump(t, phone);
    await t.tap(find.byKey(const Key('nav-more')));
    await t.pumpAndSettle();
    final sheet = find.byKey(const Key('more-sheet'));
    expect(sheet, findsOneWidget);
    final list = find.descendant(of: sheet, matching: find.byType(Scrollable));
    for (final label in ['To-do', 'Agents', 'Automations', 'Skills', 'Notes', 'Capabilities', 'Settings']) {
      await t.scrollUntilVisible(find.byKey(Key('more-$label')), 60, scrollable: list); // taller than the sheet
      expect(find.descendant(of: sheet, matching: find.text(label)), findsOneWidget, reason: label);
    }
    await t.ensureVisible(find.byKey(const Key('more-Capabilities')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('more-Capabilities')));
    await t.pumpAndSettle();
    expect(selected, [PaiTab.plugins.index]);
    expect(find.byKey(const Key('more-sheet')), findsNothing); // the sheet closed
    expect(find.text('tab: Capabilities'), findsOneWidget);
  });

  testWidgets('phone: on a tab that lives in More, the More item is the highlighted one', (t) async {
    await _pump(t, phone);
    await t.tap(find.byKey(const Key('nav-more')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('more-Notes')));
    await t.pumpAndSettle();
    final bar = t.widget<NavigationBar>(find.byType(NavigationBar));
    expect(bar.selectedIndex, 4); // the fifth slot, More
    await t.tap(find.byKey(const Key('nav-more')));
    await t.pumpAndSettle();
    expect(t.widget<ListTile>(find.byKey(const Key('more-Notes'))).selected, isTrue);
  });

  testWidgets('phone: a primary tab is one tap and highlights itself', (t) async {
    final selected = await _pump(t, phone);
    await t.tap(find.descendant(of: find.byType(NavigationBar), matching: find.text('Devices')));
    await t.pumpAndSettle();
    expect(selected, [PaiTab.devices.index]);
    expect(t.widget<NavigationBar>(find.byType(NavigationBar)).selectedIndex, 3);
  });

  testWidgets('wide screens keep every tab in the rail and have no More', (t) async {
    await _pump(t, desktop);
    expect(find.byType(NavigationBar), findsNothing);
    expect(t.widget<NavigationRail>(find.byType(NavigationRail)).destinations.length, PaiTab.visible.length);
    expect(find.byKey(const Key('nav-more')), findsNothing);
  });

  testWidgets('a bar with no secondary destinations shows no More', (t) async {
    t.view.physicalSize = phone;
    t.view.devicePixelRatio = 1;
    addTearDown(t.view.reset);
    await t.pumpWidget(
      MaterialApp(
        home: PaiShell(
          index: 0,
          onSelect: (_) {},
          onSignOut: () {},
          animateBackground: false,
          destinations: const [
            PaiDestination(icon: Icons.forum_outlined, selectedIcon: Icons.forum, label: 'Chat'),
            PaiDestination(icon: Icons.person_outline, selectedIcon: Icons.person, label: 'Profile'),
          ],
          body: const SizedBox(),
        ),
      ),
    );
    await t.pump();
    expect(find.byKey(const Key('nav-more')), findsNothing);
  });
}
