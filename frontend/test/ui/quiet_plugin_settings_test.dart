import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/plugins/plugin_settings.dart';
import 'package:pai_mobile/ui/plugins/plugin_settings_screen.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';

import 'golden_harness.dart';

/// The quiet plugin settings against the PluginSettings / PhonePluginSettings boards: allowed folders as rows with
/// an add field, the never-touch folders as tags, read-only as a switch row, the log patterns as rows; Save sends
/// only the changes, as the HUD screen does.
final _now = DateTime(2026, 11, 23, 14, 10);

Map<String, dynamic> _payload() => {
  'schema': {
    'type': 'object',
    'properties': {
      'allowedPaths': {
        'type': 'array',
        'title': 'Folders PAI may use',
        'description':
            'PAI can list, read and (unless read-only) change files only inside these folders on this server. Live '
            'logs and watches also read only inside them.',
        'items': {'type': 'string'},
        'default': ['/tmp/pai', '/data/pai'],
        'x-pai': {'widget': 'paths'},
      },
      'deniedPaths': {
        'type': 'array',
        'title': 'Folders PAI must never touch',
        'description':
            'Always off limits, even inside an allowed folder. System folders and common secret folders are blocked '
            'regardless.',
        'items': {'type': 'string'},
        'default': ['~/.ssh', '~/.gnupg', '~/.aws', '~/.kube', '~/.docker', '~/.config/gcloud'],
        'x-pai': {'widget': 'paths'},
      },
      'readOnly': {
        'type': 'boolean',
        'title': 'Read-only',
        'description': 'PAI may look at and read files but not write, copy, move or delete them.',
        'default': false,
      },
      'redactPatterns': {
        'type': 'array',
        'title': 'Extra patterns to hide in logs',
        'description':
            'Regular expressions. A match in a log line is replaced with [REDACTED] on this server before the line '
            'is sent anywhere. Common secrets are always hidden; this adds your own.',
        'items': {'type': 'string'},
        'default': <String>[],
      },
    },
  },
  'values': <String, dynamic>{},
  'defaults': {
    'allowedPaths': ['/tmp/pai', '/data/pai'],
    'deniedPaths': ['~/.ssh', '~/.gnupg', '~/.aws', '~/.kube', '~/.docker', '~/.config/gcloud'],
    'readOnly': false,
    'redactPatterns': <String>[],
  },
  'effective': {
    'allowedPaths': ['/tmp/pai', '/data/pai', '/srv/logs'],
    'deniedPaths': ['~/.ssh', '~/.gnupg', '~/.aws', '~/.kube', '~/.docker', '~/.config/gcloud'],
    'readOnly': false,
    'redactPatterns': [r'customer=\w+'],
  },
};

void main() {
  setUpAll(loadPaiFonts);

  Future<List<Map<String, dynamic>>> pump(WidgetTester t, Size size, ThemeMode mode) async {
    final saves = <Map<String, dynamic>>[];
    await pumpHud(
      t,
      PaiShell(
        index: PaiTab.plugins.index,
        onSelect: (_) {},
        onSignOut: () {},
        onHelp: () {},
        animateBackground: false,
        destinations: [for (final x in PaiTab.values) x == PaiTab.tasks ? x.destination.withBadge(1) : x.destination],
        body: Navigator(
          onDidRemovePage: (_) {},
          pages: [
            const MaterialPage<void>(child: SizedBox()),
            MaterialPage<void>(
              child: PluginSettingsScreen(
                pluginId: 'files_server',
                pluginName: 'Files (server)',
                description: 'Read, write and manage files on a server device, only inside the folders you allow.',
                version: '1.1.9',
                deviceName: 'Home server',
                isThisDevice: false,
                load: () async => PluginSettings.fromJson(_payload()),
                save: (changes) async {
                  saves.add(changes);
                  return PluginSettings.fromJson(_payload());
                },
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
    return saves;
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('plugin settings, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_plugin_settings_${name}_${mode.name}');
      });
    }
  }

  testWidgets('add a folder, remove a tag, switch read-only: only the changes are saved', (t) async {
    final saves = await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(find.text('On Home server'), findsOneWidget);
    await t.enterText(find.byKey(const Key('paths-add-allowedPaths')), '/data/pai/reports/');
    await t.tap(find.byKey(const Key('paths-add-btn-allowedPaths')));
    await t.pump();
    await t.tap(find.byKey(const Key('paths-remove-deniedPaths-5')));
    await t.pump();
    await t.ensureVisible(find.byKey(const Key('setting-switch-readOnly')));
    await t.tap(find.byKey(const Key('setting-switch-readOnly')));
    await t.pump();
    await t.tap(find.byKey(const Key('settings-save')));
    await t.pump();
    expect(saves.single, {
      'allowedPaths': ['/tmp/pai', '/data/pai', '/srv/logs', '/data/pai/reports'],
      'deniedPaths': ['~/.ssh', '~/.gnupg', '~/.aws', '~/.kube', '~/.docker'],
      'readOnly': true,
    });
  });

  testWidgets('a bad folder is refused in words and nothing changes', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.enterText(find.byKey(const Key('paths-add-allowedPaths')), 'relative/dir');
    await t.tap(find.byKey(const Key('paths-add-btn-allowedPaths')));
    await t.pump();
    expect(find.byKey(const Key('setting-error-allowedPaths')), findsOneWidget);
    expect(find.byKey(const Key('paths-row-allowedPaths-3')), findsNothing);
  });
}
