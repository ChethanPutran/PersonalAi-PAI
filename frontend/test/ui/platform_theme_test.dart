import 'package:flutter/foundation.dart';
import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/ui/theme/theme.dart';

void main() {
  test('every platform gets the same page transition', () {
    for (final theme in [PaiTheme.light(), PaiTheme.dark()]) {
      final builders = theme.pageTransitionsTheme.builders;
      for (final p in TargetPlatform.values) {
        expect(builders[p], isA<ZoomPageTransitionsBuilder>(), reason: '$p');
      }
    }
  });

  test('the same density on every platform', () {
    expect(PaiTheme.dark().visualDensity, VisualDensity.standard);
    expect(PaiTheme.light().visualDensity, VisualDensity.standard);
  });

  testWidgets('scrolling is clamped (no bounce) and the mouse can drag, on every platform', (t) async {
    for (final p in TargetPlatform.values) {
      debugDefaultTargetPlatformOverride = p;
      late BuildContext ctx;
      await t.pumpWidget(
        MaterialApp(
          scrollBehavior: const PaiScrollBehavior(),
          home: Builder(
            builder: (c) {
              ctx = c;
              return const SizedBox();
            },
          ),
        ),
      );
      const b = PaiScrollBehavior();
      expect(b.getScrollPhysics(ctx), isA<ClampingScrollPhysics>(), reason: '$p');
      expect(b.dragDevices, containsAll([PointerDeviceKind.mouse, PointerDeviceKind.touch]));
    }
    debugDefaultTargetPlatformOverride = null;
  });
}
