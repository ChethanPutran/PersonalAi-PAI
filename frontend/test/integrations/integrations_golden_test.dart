// Pictures of the Integrations screens in both looks (PAI-PLG-019).
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/ui/integrations/integrations_screen.dart';

import '../ui/golden_harness.dart';
import 'fake_integrations.dart';

void main() {
  setUpAll(loadPaiFonts);

  for (final look in [AppLook.quiet, AppLook.hud]) {
    testWidgets('integrations, ${look.name}', (t) async {
      final mode = look == AppLook.quiet ? ThemeMode.light : ThemeMode.dark;
      await pumpHud(
        t,
        IntegrationsScreen(api: FakeIntegrations(connected: true)),
        size: phone,
        mode: mode,
        look: look,
      );
      await t.pump();
      await expectGolden(t, '${look.name}_integrations_phone');
      await t.tap(find.byKey(const Key('integration-github')));
      for (var i = 0; i < 4; i++) {
        await t.pump(const Duration(milliseconds: 200));
      }
      await expectGolden(t, '${look.name}_integration_page_phone');
    });
  }
}
