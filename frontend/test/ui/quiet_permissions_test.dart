import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/ui/plugins/permissions/permissions_screen.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';

import '../permissions/fakes.dart';
import 'golden_harness.dart';

/// The quiet saved permissions against the Permissions / PhonePermissions boards: one card per plugin, a row per
/// remembered approval with what it is pinned to, its scope, when it ends and Revoke (confirmed first).
final _now = DateTime(2026, 11, 23, 14, 10);

Map<String, dynamic> _grant(
  String id, {
  required String plugin,
  required String cap,
  required String device,
  String scope = 'always',
  String? preview,
  String? expires,
  int uses = 0,
  String? lastUsed,
}) => {
  'id': id,
  'scope': scope,
  'plugin_id': plugin,
  'capability': cap,
  'device_id': device,
  'binding': {'mode': 'exact', 'keys': []},
  'params_preview': preview,
  'expires_at': expires,
  'last_used_at': lastUsed,
  'use_count': uses,
  'risk': 'high',
};

final _grants = [
  _grant(
    'g1',
    plugin: 'shell',
    cap: 'shell.exec',
    device: 'desk',
    scope: 'session',
    preview: 'command=git status',
    uses: 3,
    lastUsed: '2026-11-23T13:40:00',
  ),
  _grant(
    'g2',
    plugin: 'shell',
    cap: 'shell.exec',
    device: 'desk',
    scope: 'session',
    preview: 'command=df -h',
    uses: 1,
    lastUsed: '2026-11-23T12:00:00',
  ),
  _grant('g3', plugin: 'files', cap: 'files.write', device: 'desk', preview: 'path=/home/you/reports/weekly.md'),
  _grant(
    'g4',
    plugin: 'transfer',
    cap: 'transfer.send',
    device: 'pixel',
    preview: 'path=/sdcard/DCIM/Camera, to_device=Desk Linux',
    expires: '2027-12-20T12:00:00',
    uses: 4,
    lastUsed: '2026-11-20T09:00:00',
  ),
];

void main() {
  setUpAll(loadPaiFonts);

  Future<FakeApi> pump(WidgetTester t, Size size, ThemeMode mode) async {
    final api = FakeApi();
    api.routes['GET /consents'] = (_) => {'consents': _grants};
    api.routes['DELETE /consents/g3'] = (_) => {'ok': true};
    await pumpHud(
      t,
      PaiShell(
        index: PaiTab.plugins.index,
        onSelect: (_) {},
        onSignOut: () {},
        onHelp: () {},
        animateBackground: false,
        destinations: [for (final x in PaiTab.values) x.destination],
        body: Navigator(
          onDidRemovePage: (_) {},
          pages: [
            const MaterialPage<void>(child: SizedBox()),
            MaterialPage<void>(
              child: PermissionsScreen(
                service: fastService(api),
                backLabel: 'Capabilities',
                deviceNames: const {'desk': 'Desk Linux', 'pixel': 'Pixel 8'},
              ),
            ),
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
    return api;
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('permissions, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_permissions_${name}_${mode.name}');
      });
    }
  }

  testWidgets('rows show what they are pinned to, the scope and when they end', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(find.byKey(const Key('permissions-group-shell')), findsOneWidget);
    expect(t.widget<Text>(find.byKey(const Key('pinned-g1'))).data, 'command: git status');
    expect(
      t.widget<Text>(find.byKey(const Key('pinned-g4'))).data,
      'path: /sdcard/DCIM/Camera · to_device: Desk Linux',
    );
    expect(t.widget<Text>(find.byKey(const Key('when-g1'))).data, startsWith('ends with the session'));
    expect(t.widget<Text>(find.byKey(const Key('when-g3'))).data, 'no expiry · never used');
    expect(find.text('Session'), findsNWidgets(2));
    expect(find.text('Always'), findsNWidgets(2));
  });

  testWidgets('Revoke asks first, then removes the row and tells the server', (t) async {
    final api = await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('revoke-g3')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('revoke-cancel')));
    await t.pumpAndSettle();
    expect(find.byKey(const Key('grant-g3')), findsOneWidget);
    expect(api.where('DELETE', '/consents'), isEmpty);
    await t.tap(find.byKey(const Key('revoke-g3')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('revoke-confirm')));
    await t.pumpAndSettle();
    expect(find.byKey(const Key('grant-g3')), findsNothing);
    expect(api.where('DELETE', '/consents/g3'), hasLength(1));
  });

  testWidgets('phone search narrows the rows', (t) async {
    await pump(t, const Size(390, 844), ThemeMode.light);
    await t.enterText(find.byKey(const Key('permissions-search')), 'transfer');
    await t.pump();
    expect(find.byKey(const Key('grant-g4')), findsOneWidget);
    expect(find.byKey(const Key('grant-g1')), findsNothing);
  });
}
