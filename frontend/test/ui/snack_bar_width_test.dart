// A snackbar is a compact message in the middle, not a bar across the window (ISS-0502): both looks, phone and desktop.
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/ui/theme/theme.dart';

import 'golden_harness.dart';

void main() {
  setUpAll(loadPaiFonts);

  for (final look in [AppLook.quiet, AppLook.hud]) {
    for (final (size, width) in [
      (const Size(360, 740), 306.0),
      (const Size(1400, 900), 400.0),
    ]) {
      testWidgets('${look.name} ${size.width.round()} px', (tester) async {
        tester.view
          ..physicalSize = size
          ..devicePixelRatio = 1;
        addTearDown(tester.view.reset);
        await tester.pumpWidget(
          MaterialApp(
            theme: PaiTheme.light(look: look),
            builder: (_, child) => PaiSnackBarWidth(child: child!),
            home: const Scaffold(),
          ),
        );
        ScaffoldMessenger.of(tester.element(find.byType(Scaffold)))
            .showSnackBar(
              SnackBar(
                content: const Text(
                  'Could not reach the PAI server. Check the address in Settings and try again.',
                ),
                action: SnackBarAction(label: 'Retry', onPressed: () {}),
              ),
            );
        await tester.pumpAndSettle();
        final box = tester.getRect(
          find
              .descendant(
                of: find.byType(SnackBar),
                matching: find.byType(Material),
              )
              .first,
        );
        expect(box.width, width);
        expect(box.center.dx, size.width / 2);
        expect(
          box.bottom,
          lessThan(size.height),
          reason: 'it still floats above the edge',
        );
        expect(tester.takeException(), isNull);
      });
    }
  }
}
