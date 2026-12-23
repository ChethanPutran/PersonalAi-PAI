import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/ui/shell/pai_quiet_shell.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';
import 'package:pai_mobile/ui/theme/theme.dart';
import 'package:pai_mobile/ui/widgets/hud/hud.dart';
import 'package:pai_mobile/ui/widgets/pai/pai.dart';

import 'golden_harness.dart';

/// The quiet look's navigation as in the reviewed mockups (PAI-FE-011): sidebar with groups, search and the account
/// row on desktop; tab bar and More page on phones.
class _Host extends StatefulWidget {
  const _Host({required this.selected, this.onSignOut, this.onHelp, this.badge});
  final List<int> selected;
  final VoidCallback? onSignOut;
  final VoidCallback? onHelp;
  final int? badge;

  @override
  State<_Host> createState() => _HostState();
}

class _HostState extends State<_Host> {
  int index = 0;

  @override
  Widget build(BuildContext context) {
    final tabs = PaiTab.visible;
    return PaiShell(
      index: index,
      onSelect: (i) {
        widget.selected.add(i);
        setState(() => index = i);
      },
      onSignOut: widget.onSignOut ?? () {},
      onHelp: widget.onHelp,
      accountName: 'Sam Rivera',
      animateBackground: false,
      destinations: [for (final t in tabs) t == PaiTab.tasks ? t.destination.withBadge(widget.badge) : t.destination],
      body: Center(child: Text('tab: ${tabs[index].label}')),
    );
  }
}

void main() {
  setUpAll(loadPaiFonts);

  // The mockups' backgrounds are flat (white / #161618): screens outside the shell (sign-in, Help, pushed pages) must
  // not show a glow or gradient behind them in the quiet look.
  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    testWidgets('the quiet backdrop is the flat window colour, ${mode.name}', (t) async {
      await pumpHud(
        t,
        const HudBackground(child: SizedBox.expand()),
        mode: mode,
        look: AppLook.quiet,
      );
      final box = t.widget<ColoredBox>(
        find.descendant(of: find.byType(HudBackground), matching: find.byType(ColoredBox)).first,
      );
      final design = t.element(find.byType(HudBackground)).design;
      expect(box.color, design.base);
      final gradients = t
          .widgetList<DecoratedBox>(
            find.descendant(of: find.byType(HudBackground), matching: find.byType(DecoratedBox)),
          )
          .where((b) => b.decoration is BoxDecoration && (b.decoration as BoxDecoration).gradient != null);
      expect(gradients, isEmpty);
    });
  }

  test('initials come from the first and last name, "YO" without one', () {
    expect(paiInitials('Sam Rivera'), 'SR');
    expect(paiInitials('  ada  '), 'AD');
    expect(paiInitials('Jean Paul Sartre'), 'JS');
    expect(paiInitials('sam.rivera@example.com'), 'SR');
    expect(paiInitials('ada7@example.com'), 'AD');
    expect(paiInitials(null), 'YO');
    expect(paiInitials(''), 'YO');
  });

  test('every glyph parses', () {
    for (final entry in PaiGlyphs.all.entries) {
      expect(() => parseSvgPath(entry.value.stroke), returnsNormally, reason: entry.key);
      if (entry.value.fill.isNotEmpty) expect(() => parseSvgPath(entry.value.fill), returnsNormally);
    }
    expect(() => parseSvgPath('X1 2'), throwsFormatException);
    expect(() => parseSvgPath('M1'), throwsFormatException);
  });

  group('desktop sidebar', () {
    testWidgets('groups under the mockups\' headings, Settings only behind the account row', (t) async {
      final selected = <int>[];
      await pumpHud(
        t,
        _Host(selected: selected),
        size: const Size(1280, 800),
        look: AppLook.quiet,
      );
      final sidebar = find.byKey(const Key('quiet-sidebar'));
      for (final heading in ['Automate', 'Files', 'Manage', 'Developer']) {
        expect(
          find.descendant(of: sidebar, matching: find.text(heading)),
          findsOneWidget,
          reason: heading,
        );
      }
      for (final label in ['Home', 'Assistant', 'Activity', 'Watches', 'Documents', 'Transfers', 'Capabilities']) {
        expect(
          find.descendant(of: sidebar, matching: find.text(label)),
          findsOneWidget,
          reason: label,
        );
      }
      expect(find.descendant(of: sidebar, matching: find.text('Settings')), findsNothing);
      expect(find.text('Your account'), findsOneWidget);

      await t.tap(find.text('Watches'));
      await t.pump();
      expect(selected, [PaiTab.watches.index]);
      expect(find.text('tab: Watches'), findsOneWidget);
    });

    testWidgets('search narrows the list; Enter opens the first match', (t) async {
      final selected = <int>[];
      await pumpHud(
        t,
        _Host(selected: selected),
        size: const Size(1280, 800),
        look: AppLook.quiet,
      );
      await t.enterText(find.byKey(const Key('sidebar-search')), 'tran');
      await t.pump();
      final sidebar = find.byKey(const Key('quiet-sidebar'));
      expect(find.descendant(of: sidebar, matching: find.text('Transfers')), findsOneWidget);
      expect(find.descendant(of: sidebar, matching: find.text('Home')), findsNothing);
      await t.testTextInput.receiveAction(TextInputAction.done);
      await t.pump();
      expect(selected, [PaiTab.transfers.index]);
      expect(find.descendant(of: sidebar, matching: find.text('Home')), findsOneWidget); // search cleared
    });

    testWidgets('the account row opens Settings or signs out after asking', (t) async {
      final selected = <int>[];
      var signedOut = 0;
      await pumpHud(
        t,
        _Host(selected: selected, onSignOut: () => signedOut++),
        size: const Size(1280, 800),
        look: AppLook.quiet,
      );
      expect(find.text('SR'), findsOneWidget);
      await t.tap(find.byKey(const Key('account-row')));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('account-settings')));
      await t.pumpAndSettle();
      expect(selected, [PaiTab.profile.index]);
      await t.tap(find.byKey(const Key('account-row')));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('account-sign-out')));
      await t.pumpAndSettle();
      // Asked first (board SignOut): nothing happens until Sign out is chosen.
      expect(signedOut, 0);
      await t.tap(find.byKey(const Key('sign-out-confirm')));
      await t.pumpAndSettle();
      expect(signedOut, 1);
    });

    testWidgets('a count shows on its entry', (t) async {
      await pumpHud(
        t,
        _Host(selected: [], badge: 3),
        size: const Size(1280, 800),
        look: AppLook.quiet,
      );
      expect(find.text('3'), findsOneWidget);
    });

    testWidgets('tablet: an icon rail with tooltips', (t) async {
      final selected = <int>[];
      await pumpHud(
        t,
        _Host(selected: selected),
        size: const Size(900, 700),
        look: AppLook.quiet,
      );
      expect(find.text('Automate'), findsNothing);
      expect(find.byTooltip('Agents'), findsOneWidget);
      await t.tap(find.byTooltip('Agents'));
      await t.pump();
      expect(selected, [PaiTab.agents.index]);
    });
  });

  group('phone', () {
    testWidgets('a tab bar with Home, Assistant, Activity, Devices and More', (t) async {
      await pumpHud(
        t,
        _Host(selected: [], badge: 1),
        size: const Size(390, 844),
        look: AppLook.quiet,
      );
      final bar = find.byKey(const Key('quiet-tabbar'));
      for (final label in ['Home', 'Assistant', 'Activity', 'Devices', 'More']) {
        expect(
          find.descendant(of: bar, matching: find.text(label)),
          findsOneWidget,
          reason: label,
        );
      }
      expect(find.descendant(of: bar, matching: find.text('Agents')), findsNothing);
      expect(find.bySemanticsLabel('Activity, 1 waiting'), findsOneWidget);
    });

    testWidgets('More lists the rest in groups with the account card; a row opens its tab', (t) async {
      final selected = <int>[];
      var help = 0;
      await pumpHud(
        t,
        _Host(selected: selected, onHelp: () => help++),
        size: const Size(390, 844),
        look: AppLook.quiet,
      );
      await t.tap(find.byKey(const Key('nav-more')));
      await t.pump();
      final page = find.byKey(const Key('more-sheet'));
      expect(find.descendant(of: page, matching: find.text('Your account')), findsOneWidget);
      for (final heading in ['Automate', 'Files', 'Manage', 'Support']) {
        await t.scrollUntilVisible(find.text(heading), 100, scrollable: find.byType(Scrollable).first);
        expect(find.text(heading), findsOneWidget, reason: heading);
      }
      await t.tap(find.byKey(const Key('more-Help')));
      expect(help, 1);
      await t.scrollUntilVisible(
        find.byKey(const Key('more-Documents')),
        -100,
        scrollable: find.byType(Scrollable).first,
      );
      await t.tap(find.byKey(const Key('more-Documents')));
      await t.pump();
      expect(selected, [PaiTab.documents.index]);
      expect(find.text('tab: Documents'), findsOneWidget);
      expect(find.byKey(const Key('more-sheet')), findsNothing);
      // A tab opened from More is not a pushed route, so the shell gives it its own way back.
      await t.tap(find.byKey(const Key('more-back')));
      await t.pump();
      expect(find.byKey(const Key('more-sheet')), findsOneWidget);
    });

    testWidgets('the account card opens Settings', (t) async {
      final selected = <int>[];
      await pumpHud(
        t,
        _Host(selected: selected),
        size: const Size(390, 844),
        look: AppLook.quiet,
      );
      await t.tap(find.byKey(const Key('nav-more')));
      await t.pump();
      await t.tap(find.byKey(const Key('more-Settings')));
      await t.pump();
      expect(selected, [PaiTab.profile.index]);
    });
  });
}
