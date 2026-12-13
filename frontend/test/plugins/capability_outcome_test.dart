import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/plugins/capability_outcome.dart';
import 'package:pai_mobile/ui/plugins/plugins_screen.dart';
import 'package:pai_mobile/ui/widgets/hud/hud.dart';

import '../ui/fakes.dart';
import '../ui/golden_harness.dart';

void main() {
  setUpAll(loadPaiFonts);

  test('every plugin in the registry has a primary outcome, so none lands in "Other" by accident', () {
    final registry = Directory('../plugin_registry/plugins');
    expect(registry.existsSync(), isTrue, reason: 'run from frontend/ in a full checkout');
    final ids = [
      for (final entry in registry.listSync())
        if (entry is Directory) entry.uri.pathSegments.where((s) => s.isNotEmpty).last,
    ];
    expect(ids, isNotEmpty);
    final missing = [
      for (final id in ids)
        if (!kPluginOutcomes.containsKey(id)) id,
    ];
    expect(missing, isEmpty, reason: 'add these to kPluginOutcomes in lib/plugins/capability_outcome.dart');
  });

  test('the built-in plugins the user switches on have an outcome too', () {
    for (final id in ['agent', 'web_search', 'notes', 'maps', 'documents']) {
      expect(kPluginOutcomes.containsKey(id), isTrue, reason: id);
    }
  });

  test('an unknown plugin is Other, never dropped, and the table never maps to Other on purpose', () {
    expect(outcomeOfPlugin('some_new_plugin'), CapabilityOutcome.other);
    expect(kPluginOutcomes.values, isNot(contains(CapabilityOutcome.other)));
  });

  test('grouping keeps each plugin once, in outcome order, and leaves out empty groups', () {
    final groups = groupByOutcome([
      plugin('camera', 'Camera', const []),
      plugin('maps', 'Maps', const []),
      plugin('mystery', 'Mystery', const []),
      plugin('location', 'Location', const []),
    ]);
    expect(groups.map((g) => g.$1), [CapabilityOutcome.know, CapabilityOutcome.control, CapabilityOutcome.other]);
    expect(groups.first.$2.map((p) => p.id), ['maps', 'location'], reason: 'order inside a group is kept');
    expect(groups.expand((g) => g.$2), hasLength(4));
  });

  testWidgets('the Capabilities screen lists this device\'s plugins under outcome headings', (t) async {
    HudBackground.debugFlat = true;
    addTearDown(() => HudBackground.debugFlat = false);
    await pumpHud(
      t,
      PluginsScreen(manager: FakePluginManager(), deviceRepository: FakeDeviceRepository(const []), thisDevice: null),
      size: const Size(400, 1400),
    );
    for (var i = 0; i < 6; i++) {
      await t.pump(const Duration(milliseconds: 60));
    }
    // FakePluginManager: camera (Control), notifications (not in the table: Other), location (Know).
    expect(find.byKey(const Key('outcome-know')), findsOneWidget);
    expect(find.byKey(const Key('outcome-control')), findsOneWidget);
    expect(find.byKey(const Key('outcome-other')), findsOneWidget);
    expect(find.byKey(const Key('outcome-build')), findsNothing);
    expect(find.text('Camera'), findsOneWidget);
    expect(find.text('Location'), findsOneWidget);
  });
}
