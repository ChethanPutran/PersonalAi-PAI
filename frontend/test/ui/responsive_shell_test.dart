import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/theme/theme.dart';

Widget _shell() => MaterialApp(
      theme: ThemeData.dark(),
      home: PaiShell(
        index: 0,
        onSelect: (_) {},
        onSignOut: () {},
        animateBackground: false,
        destinations: const [
          PaiDestination(icon: Icons.forum_outlined, selectedIcon: Icons.forum, label: 'Chat'),
          PaiDestination(icon: Icons.person_outline, selectedIcon: Icons.person, label: 'Profile'),
        ],
        body: const Scaffold(body: Center(child: Text('content'))),
      ),
    );

Future<void> _at(WidgetTester t, Size size) async {
  t.view.physicalSize = size;
  t.view.devicePixelRatio = 1;
  addTearDown(t.view.reset);
  await t.pumpWidget(_shell());
  await t.pump();
}

void main() {
  testWidgets('phone: bottom bar, no rail', (t) async {
    await _at(t, const Size(400, 800));
    expect(find.byType(NavigationBar), findsOneWidget);
    expect(find.byType(NavigationRail), findsNothing);
  });

  testWidgets('tablet: compact rail, content fills the width', (t) async {
    await _at(t, const Size(900, 700));
    final rail = t.widget<NavigationRail>(find.byType(NavigationRail));
    expect(rail.extended, isFalse);
    expect(t.getSize(find.byKey(const Key('shell-content'))).width, 900 - 88);
  });

  testWidgets('desktop: extended rail, content capped and centred, full height', (t) async {
    await _at(t, const Size(1800, 900));
    expect(t.widget<NavigationRail>(find.byType(NavigationRail)).extended, isTrue);
    final box = find.byKey(const Key('shell-content'));
    expect(t.getSize(box).width, PaiBreakpoints.contentMaxWidth);
    expect(t.getSize(box).height, greaterThan(800));
    final rail = t.getSize(find.byType(NavigationRail)).width;
    final left = t.getTopLeft(box).dx;
    expect(left, greaterThan(rail));                       // centred in the space beside the rail
  });
}
