import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/documents/document_api.dart';
import 'package:pai_mobile/documents/document_index_service.dart';
import 'package:pai_mobile/ui/plugins/widgets/all_files_access_notice.dart';
import 'package:pai_mobile/ui/plugins/widgets/document_search_section.dart';
import 'package:pai_mobile/ui/theme/theme.dart';

import '../documents/document_search_section_test.dart' show FakeController;
import 'golden_harness.dart';

/// The quiet All files access line and Document search card (boards DocumentSearch and PhoneDocumentSearch): the
/// Android Files plugin shows them in its pane on Capabilities and under its settings.
void main() {
  setUpAll(loadPaiFonts);

  FakeController controller() => FakeController(
    DocumentIndexStatus(
      server: const IndexServerStatus(files: 142, chunks: 1860, indexingEnabled: true),
      lastRun: DateTime(2026, 11, 23, 12, 10),
      lastMessage: '3 new, 1 changed.',
      allFilesAccess: false,
    ),
  );

  Future<void> pump(WidgetTester t, Size size, ThemeMode mode, FakeController c) async {
    await pumpHud(
      t,
      Builder(
        builder: (context) => Scaffold(
          backgroundColor: context.design.grouped,
          body: Align(
            alignment: Alignment.topCenter,
            child: SizedBox(
              width: size.width < 600 ? size.width : 400,
              child: ListView(
                padding: const EdgeInsets.all(20),
                children: [
                  AllFilesAccessNotice(statusProbe: () async => false, openSettings: () async => true),
                  const SizedBox(height: 14),
                  DocumentSearchSection(controller: c, now: () => DateTime(2026, 11, 23, 14, 10)),
                ],
              ),
            ),
          ),
        ),
      ),
      size: size,
      mode: mode,
      look: AppLook.quiet,
    );
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('document search, $name, ${mode.name}', (t) async {
        await pump(t, size, mode, controller());
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_document_search_${name}_${mode.name}');
      });
    }
  }

  testWidgets('the status, Index now, Clear index (asked first) and Turn on work in the quiet card', (t) async {
    final c = controller();
    await pump(t, const Size(390, 844), ThemeMode.light, c);
    expect(find.text('142 files indexed (1860 text chunks).'), findsOneWidget);
    expect(find.textContaining('Last run 2 h ago'), findsOneWidget);
    expect(find.byKey(const Key('open-all-files-access')), findsOneWidget);
    await t.tap(find.byKey(const Key('doc-index-now')));
    await t.pump();
    await t.pump(const Duration(milliseconds: 100));
    expect(c.indexed, 1);
    expect(find.byKey(const Key('doc-message')), findsOneWidget);
    await t.tap(find.byKey(const Key('doc-clear')));
    await t.pump();
    await t.pump(const Duration(milliseconds: 300));
    expect(c.cleared, 0);
    await t.tap(find.byKey(const Key('doc-clear-confirm')));
    await t.pump();
    await t.pump(const Duration(milliseconds: 300));
    expect(c.cleared, 1);
  });
}
