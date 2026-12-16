import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/help/help_content.dart';
import 'package:pai_mobile/ui/help/help_screen.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';

import 'golden_harness.dart';

/// The quiet Help against the Help / PhoneHelp boards: search, the topics as cards (rows on a phone) that open a
/// page with what PAI can do and a sentence to try, the common questions folding open in place, who to ask.
final _now = DateTime(2026, 11, 23, 14, 10);

void main() {
  setUpAll(loadPaiFonts);

  Future<void> pump(WidgetTester t, Size size, ThemeMode mode) async {
    await pumpHud(
      t,
      PaiShell(
        index: PaiTab.home.index,
        onSelect: (_) {},
        onSignOut: () {},
        onHelp: () {},
        animateBackground: false,
        destinations: [for (final x in PaiTab.values) x.destination],
        body: Navigator(
          onDidRemovePage: (_) {},
          pages: const [
            MaterialPage<void>(child: SizedBox()),
            MaterialPage<void>(child: HelpScreen()),
          ],
        ),
      ),
      size: size,
      mode: mode,
      look: AppLook.quiet,
      now: _now,
    );
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('help, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_help_${name}_${mode.name}');
      });
    }
  }

  testWidgets('the first question is open; tapping another opens it', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(find.byKey(const Key('help-answer-0')), findsOneWidget);
    expect(find.byKey(const Key('help-answer-1')), findsNothing);
    await t.ensureVisible(find.byKey(const Key('help-question-1')));
    await t.tap(find.byKey(const Key('help-question-1')));
    await t.pump();
    expect(find.byKey(const Key('help-answer-1')), findsOneWidget);
  });

  testWidgets('search narrows topics and questions', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.enterText(find.byKey(const Key('help-search')), 'flashlight');
    await t.pump();
    expect(find.byKey(const ValueKey('help-Notifications, flashlight, volume, media')), findsOneWidget);
    expect(find.byKey(const ValueKey('help-Camera')), findsNothing);
    await t.enterText(find.byKey(const Key('help-search')), 'zzzz');
    await t.pump();
    expect(find.byKey(const Key('help-no-match')), findsOneWidget);
  });

  testWidgets('a topic opens its page with an example and goes back', (t) async {
    await pump(t, const Size(390, 844), ThemeMode.light);
    final topic = kHelpTopics.firstWhere((x) => x.title == 'Camera');
    await t.ensureVisible(find.byKey(const ValueKey('help-Camera')));
    await t.tap(find.byKey(const ValueKey('help-Camera')));
    for (var i = 0; i < 10; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(find.text('“${topic.say}”'), findsOneWidget);
    for (final c in topic.can) {
      expect(find.text(c), findsOneWidget);
    }
    await t.tap(find.byKey(const Key('help-back')).last);
    for (var i = 0; i < 10; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(find.byKey(const Key('help-list')), findsOneWidget);
  });
}
