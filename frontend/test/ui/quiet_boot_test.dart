import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/ui/shell/boot_screen_quiet.dart';

import 'golden_harness.dart';

/// The quiet start-up screen: the PAI mark, "PAI" and what the app is doing.
void main() {
  setUpAll(loadPaiFonts);

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('boot, $name, ${mode.name}', (t) async {
        await pumpHud(
          t,
          const QuietBootScreen(message: 'Connecting to your PAI server…'),
          size: size,
          mode: mode,
          look: AppLook.quiet,
        );
        await t.pump(const Duration(milliseconds: 100));
        expect(find.byKey(const Key('boot-mark')), findsOneWidget);
        expect(find.text('Connecting to your PAI server…'), findsOneWidget);
        await expectGolden(t, 'quiet_boot_${name}_${mode.name}');
      });
    }
  }
}
