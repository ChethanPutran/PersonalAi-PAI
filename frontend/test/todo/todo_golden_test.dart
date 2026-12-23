// Pictures of the To-do screen in both looks (PAI-BIP-012).
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/ui/todo/todo_screen.dart';

import '../ui/golden_harness.dart';
import 'fake_todo.dart';

void main() {
  setUpAll(loadPaiFonts);

  for (final (look, size, name) in [
    (AppLook.quiet, phone, 'quiet_todo_phone'),
    (AppLook.quiet, desktop, 'quiet_todo_desktop'),
    (AppLook.hud, phone, 'hud_todo_phone'),
  ]) {
    testWidgets(name, (t) async {
      final screen = TodoScreen(api: FakeTodo(DateTime.now()), onTurnOn: () async {});
      final mode = look == AppLook.quiet ? ThemeMode.light : ThemeMode.dark;
      await pumpHud(t, screen, size: size, mode: mode, look: look);
      await t.pump();
      await expectGolden(t, name);
    });
  }
}
