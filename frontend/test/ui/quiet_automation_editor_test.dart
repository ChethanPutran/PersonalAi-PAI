import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/ui/schedules/schedule_editor_sheet.dart';
import 'package:pai_mobile/ui/theme/theme.dart';

import '../schedules/fakes.dart';
import 'fakes.dart';
import 'golden_harness.dart';

/// The quiet automation editor (boards AutomationEditor and PhoneAutomationEditor): a dialog with labelled fields on
/// desktop, a sheet of grouped rows on a phone. What it sends is the HUD editor's.
void main() {
  setUpAll(loadPaiFonts);

  Future<void> settle(WidgetTester t, [int n = 6]) async {
    for (var i = 0; i < n; i++) {
      await t.pump(const Duration(milliseconds: 60));
    }
  }

  Future<FakeSchedulesApi> pump(WidgetTester t, Size size, ThemeMode mode) async {
    final api = FakeSchedulesApi();
    final phone = size.width < 600;
    final editor = ScheduleEditorSheet(service: api, profileService: FakeProfileService(), currentDeviceId: 'pixel-8');
    await pumpHud(
      t,
      Builder(
        builder: (context) => Scaffold(
          backgroundColor: phone ? context.design.grouped : context.design.canvas,
          body: phone
              ? SafeArea(child: editor)
              : Center(
                  child: Dialog(
                    insetPadding: const EdgeInsets.symmetric(horizontal: 24, vertical: 40),
                    clipBehavior: Clip.antiAlias,
                    child: ConstrainedBox(
                      constraints: const BoxConstraints(maxWidth: 520, maxHeight: 760),
                      child: IntrinsicHeight(child: editor),
                    ),
                  ),
                ),
        ),
      ),
      size: size,
      mode: mode,
      look: AppLook.quiet,
      now: kNow,
    );
    await settle(t);
    await t.tap(find.byKey(const Key('editor-kind-plugin')));
    await settle(t);
    await t.enterText(find.byKey(const Key('editor-title')), 'Morning photo');
    await t.tap(find.byKey(const Key('editor-action')));
    await settle(t);
    await t.tap(find.text('camera.capture').last);
    await settle(t, 10);
    await t.tap(find.byKey(const Key('editor-repeat')));
    await settle(t);
    await t.tap(find.text('Daily').last);
    await settle(t, 10);
    return api;
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('automation editor, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_automation_editor_${name}_${mode.name}');
      });
    }
  }

  testWidgets('the quiet editor shows the approval note and saves the plugin action', (t) async {
    final api = await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(find.byKey(const Key('editor-consent-note')), findsOneWidget);
    expect(find.byKey(const Key('editor-summary')), findsOneWidget);
    await t.enterText(find.widgetWithText(TextField, 'Name *'), 'sunrise');
    await settle(t);
    await t.ensureVisible(find.byKey(const Key('editor-save')));
    await settle(t);
    await t.tap(find.byKey(const Key('editor-save')));
    await settle(t, 10);
    expect(api.created, hasLength(1));
    expect(api.created.single['capability'], 'camera.capture');
    expect(api.created.single['targetDeviceId'], 'pixel-8');
    expect(api.created.single['parameters'], containsPair('name', 'sunrise'));
  });

  Future<FakeSchedulesApi> saved(WidgetTester t, Size size, ThemeMode mode) async {
    final api = await pump(t, size, mode);
    await t.enterText(find.widgetWithText(TextField, 'Name *'), 'sunrise');
    await settle(t);
    await t.ensureVisible(find.byKey(const Key('editor-save')));
    await settle(t);
    await t.tap(find.byKey(const Key('editor-save')));
    await settle(t, 10);
    return api;
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('automation saved, $name, ${mode.name}', (t) async {
        await saved(t, size, mode);
        expect(find.byKey(const Key('editor-saved')), findsOneWidget);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_automation_saved_${name}_${mode.name}');
      });
    }
  }

  testWidgets('saved: the quiet view offers approval and approves only through the dialog', (t) async {
    final api = await saved(t, const Size(1280, 800), ThemeMode.light);
    expect(api.approved, isEmpty, reason: 'saving must not approve');
    expect(find.text('"Morning photo" is saved.'), findsOneWidget);
    expect(find.byKey(const Key('saved-consent-note')), findsOneWidget);
    await t.tap(find.byKey(const Key('saved-approve')));
    await settle(t);
    expect(find.text('Approve this to run on its own?'), findsOneWidget);
    expect(api.approved, isEmpty, reason: 'the dialog alone approves nothing');
    await t.tap(find.widgetWithText(FilledButton, 'Approve'));
    await settle(t);
    expect(api.approved, [('new', 30)]);
  });
}
