// The quiet look's dialogs (boards on "Flows and dialogs", PAI-FE-011): confirm, plugin install and update, the file
// chooser, open a terminal, agent recovery and a failed watch's last lines. A card on a desktop, a sheet on a phone.
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/agents/agent_recovery.dart';
import 'package:pai_mobile/agents/agent_service.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/channels/channel_api.dart' show ChannelRefusal;
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/plugins/models/plugin_info.dart';
import 'package:pai_mobile/plugins/models/plugin_update.dart';
import 'package:pai_mobile/plugins/plugin_settings.dart';
import 'package:pai_mobile/terminal/terminal_api.dart';
import 'package:pai_mobile/transfer/transfer_policy.dart';
import 'package:pai_mobile/ui/plugins/widgets/plugin_install_dialog.dart';
import 'package:pai_mobile/ui/plugins/widgets/plugin_update_sheet.dart';
import 'package:pai_mobile/ui/terminal/open_terminal.dart';
import 'package:pai_mobile/ui/theme/theme.dart';
import 'package:pai_mobile/ui/transfers/accessible_file_picker.dart';
import 'package:pai_mobile/ui/transfers/transfers_screen.dart' show PickedFile;
import 'package:pai_mobile/ui/watches/watches_screen.dart';
import 'package:pai_mobile/ui/widgets/confirm_dialog.dart';
import 'package:pai_mobile/ui/widgets/pai/pai.dart';
import 'package:pai_mobile/watch/watch_api.dart';

import 'golden_harness.dart';

const _desk = Size(1280, 800);
const _phone = Size(390, 844);

/// A blank screen with one button that runs [open] (the dialog under test).
Widget _host(Future<void> Function(BuildContext c) open) => Builder(
  builder: (c) => Scaffold(
    backgroundColor: c.design.base,
    body: Center(
      child: TextButton(key: const Key('open'), onPressed: () => open(c), child: const Text('open')),
    ),
  ),
);

Future<void> _settle(WidgetTester t) async {
  for (var i = 0; i < 5; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

Future<void> _show(
  WidgetTester t,
  Future<void> Function(BuildContext c) open, {
  Size size = _desk,
  ThemeMode mode = ThemeMode.light,
}) async {
  await pumpHud(t, _host(open), size: size, mode: mode, look: AppLook.quiet);
  await t.tap(find.byKey(const Key('open')));
  for (var i = 0; i < 6; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

final _filesServer = PluginInfo(
  id: 'files_server',
  name: 'Files (server)',
  version: '1.1.9',
  type: PluginLanguage.python,
  runtimeKind: RuntimeKind.server,
  runtimeSpec: const PluginRuntimeSpec(kind: RuntimeKind.server, language: PluginLanguage.python, nativeModule: ''),
  capabilities: const [
    'files.list',
    'files.read',
    'files.write',
    'files.move',
    'files.delete',
    'files.stat',
    'files.grep',
    'files.hash',
    'files.read_many',
    'files.mkdir',
    'files.copy',
    'files.find',
    'files.tail',
    'files.watch',
  ],
);

PluginSettings _settings() => PluginSettings.fromJson({
  'schema': {
    'type': 'object',
    'properties': {
      'allowedPaths': {
        'type': 'array',
        'title': 'Folders PAI may use',
        'description': 'System and secret folders (/etc, ~/.ssh, ...) stay off limits whatever you add.',
        'items': {'type': 'string'},
        'default': ['/tmp/pai', '/data/pai'],
        'x-pai': {'widget': 'paths'},
      },
      'readOnly': {
        'type': 'boolean',
        'title': 'Read-only',
        'description': 'Look at and read files, never change them',
        'default': false,
      },
    },
  },
  'values': <String, dynamic>{},
  'defaults': {
    'allowedPaths': ['/tmp/pai', '/data/pai'],
    'readOnly': false,
  },
  'effective': {
    'allowedPaths': ['/tmp/pai', '/data/pai'],
    'readOnly': false,
  },
});

const _update = PluginUpdate(
  pluginId: 'files_server',
  installedVersion: '1.1.7',
  latestVersion: '1.1.9',
  updateAvailable: true,
  blocked: BlockedUpdate(version: '1.2.0', reason: 'needs Python 3.12; Home server has 3.10.'),
  addedCapabilities: ['files.read_many'],
  changedCapabilities: ['files.list'],
  changelog: [
    ChangelogEntry(version: '1.1.8', features: ['Read several files in one step (files.read_many).']),
    ChangelogEntry(
      version: '1.1.9',
      features: ['files.list returns structured items, so a plan can pick the largest or newest.'],
      fixes: ['Faster listing of large folders.'],
    ),
  ],
);

DeviceInfo _device(String id, String name) => DeviceInfo(
  id: id,
  name: name,
  appVersion: '1',
  runtimeVersion: '1',
  platform: 'linux',
  osVersion: '6',
  architecture: 'x86_64',
  deviceType: 'server',
  status: 'online',
  connected: true,
);

class _TerminalApi implements TerminalApi {
  bool switchOn = false;
  final opens = <String>[];
  @override
  Future<TerminalOpened> open(String deviceId, String pw) async {
    opens.add(deviceId);
    if (!switchOn) throw ChannelRefusal('The terminal is turned off for this device.', status: 403);
    throw ChannelRefusal('Wrong password.', status: 403);
  }

  @override
  Future<void> close(String sessionId) async {}
  @override
  Uri streamUri(String sessionId, String ticket, int cols, int rows) => Uri.parse('ws://x');
  @override
  Future<bool> access(String deviceId) async => switchOn;
  @override
  Future<bool> setAccess(String deviceId, bool allow) async => switchOn = allow;
}

const _agent = AgentRunInfo(
  id: 'a1',
  name: 'Photo sorter',
  goal: 'Sort the photos from the trip into folders by day',
  state: AgentRunState.paused,
  steps: 14,
  pauseReason: 'device_offline',
);

final _watch = const WatchView(
  id: 'w1',
  name: 'Nightly photo sync',
  deviceId: 'srv',
  status: 'error',
  condition: 'error',
  summary: 'rsync failed',
  contextEnabled: true,
  contextSaved: true,
);

final _saved = FailureContext(
  lines: const [
    '2026/12/12/IMG_4412.jpg',
    'rsync: send_files failed to open "/data/photos/.tmp/IMG_4413.jpg": Permission denied (13)',
    'rsync: connection to pai@[REDACTED] closed',
    'rsync error: some files/attrs were not transferred (code 23) at main.c(1338)',
  ],
  capturedAt: DateTime(2026, 12, 12, 2, 14),
  expiresAt: DateTime(2026, 12, 14, 2, 14),
);

TransferPolicy _policy() => TransferPolicy(
  config: () async => {
    'allowedPaths': ['~/Documents'],
  },
  filesInstalled: () => true,
  isAndroid: false,
  home: '/home/me',
  appRoots: () async => const [],
  canonicalize: (p) => p,
);

final _fs = <String, List<FsEntry>>{
  '/home/me/Documents': [const FsEntry('/home/me/Documents/Reports', isDir: true)],
  '/home/me/Documents/Reports': [
    const FsEntry('/home/me/Documents/Reports/2026', isDir: true),
    FsEntry('/home/me/Documents/Reports/Q3 review.pdf', isDir: false, size: 2516582, modified: DateTime(2026, 11, 12)),
    FsEntry('/home/me/Documents/Reports/Budget 2027.xlsx', isDir: false, size: 325632, modified: DateTime(2026, 12, 2)),
    FsEntry('/home/me/Documents/Reports/notes-week-49.md', isDir: false, size: 6144, modified: DateTime(2026, 12, 5)),
  ],
};

Future<List<FsEntry>> _lister(String d) async => _fs[d] ?? const [];

/// Every dialog, keyed by its golden name.
final Map<String, Future<void> Function(BuildContext c)> _dialogs = {
  'confirm': (c) => confirmDestructive(
    c,
    eyebrow: 'Notes · Delete',
    title: 'Delete this note?',
    message: '“Parking spot” will be deleted for good.',
    confirmLabel: 'Delete',
  ),
  'plugin_install': (c) => showPluginInstallDialog(
    c,
    pluginName: 'Files (server)',
    targetName: 'Home server',
    isThisDevice: false,
    settings: _settings(),
    plugin: _filesServer,
    onInstall: (_) async {},
  ),
  'plugin_update': (c) => showPluginUpdateSheet(c, plugin: _filesServer, update: _update, deviceName: 'Home server'),
  'terminal_prompt': (c) => openTerminal(
    c,
    api: _TerminalApi(),
    devices: () => [_device('desk', 'Desk Linux'), _device('srv', 'Home server')],
    thisDeviceId: 'desk',
  ),
  'agent_recovery': (c) => showAgentRecoveryDialog(c, _agent),
  'watch_failure': (c) => showPaiDialog<void>(
    c,
    maxWidth: 560,
    phoneSheet: false,
    builder: (_) => QuietFailureLines(watch: _watch, deviceName: 'Home server', saved: _saved),
  ),
  'send_file': (c) => showAccessibleFilePicker(c, policy: _policy(), lister: _lister),
};

/// Opens the file chooser and walks into Documents/Reports, choosing Q3 review.pdf.
Future<void> _intoReports(WidgetTester t) async {
  await t.tap(find.byKey(const Key('open-/home/me/Documents')));
  await t.pump(const Duration(milliseconds: 200));
  await t.tap(find.byKey(const Key('open-/home/me/Documents/Reports')));
  await t.pump(const Duration(milliseconds: 200));
  await t.tap(find.byKey(const Key('open-/home/me/Documents/Reports/Q3 review.pdf')));
  await t.pump(const Duration(milliseconds: 200));
}

void main() {
  setUpAll(loadPaiFonts);

  group('goldens', () {
    for (final name in _dialogs.keys) {
      for (final (label, size) in [('desktop', _desk), ('phone', _phone)]) {
        for (final mode in [ThemeMode.light, ThemeMode.dark]) {
          final m = mode == ThemeMode.light ? 'light' : 'dark';
          testWidgets('quiet $name $label $m', (t) async {
            await _show(t, _dialogs[name]!, size: size, mode: mode);
            if (name == 'send_file') await _intoReports(t);
            if (name == 'terminal_prompt') {
              await t.enterText(find.byKey(const ValueKey('terminal-password')), 'secret-pass');
              await t.tap(find.byKey(const ValueKey('terminal-open')));
              await t.pump(const Duration(milliseconds: 200));
            }
            await expectGolden(t, 'quiet_${name}_${label}_$m');
          });
        }
      }
    }
  });

  testWidgets('quiet confirm: the action returns true, Cancel false; a phone shows it as a sheet', (t) async {
    bool? answer;
    await _show(
      t,
      (c) async => answer = await confirmDestructive(c, title: 'Stop?', message: 'It stops.', confirmLabel: 'Stop'),
      size: _phone,
    );
    expect(find.byType(BottomSheet), findsOneWidget);
    await t.tap(find.byKey(const Key('destructive-confirm')));
    await _settle(t);
    expect(answer, isTrue);
    await t.tap(find.byKey(const Key('open')));
    await _settle(t);
    expect(find.byType(BottomSheet), findsOneWidget);
    await t.tap(find.byKey(const Key('destructive-cancel')));
    await _settle(t);
    expect(answer, isFalse);
  });

  testWidgets('quiet plugin install: shows version, target and what it can do, Install runs the install', (t) async {
    Map<String, dynamic>? sent;
    bool? result;
    await _show(
      t,
      (c) async => result = await showPluginInstallDialog(
        c,
        pluginName: 'Files (server)',
        targetName: 'Home server',
        isThisDevice: false,
        settings: _settings(),
        plugin: _filesServer,
        onInstall: (config) async => sent = config,
      ),
    );
    expect(find.text('Install Files (server)'), findsOneWidget);
    expect(find.text('Files (server) 1.1.9 · Python'), findsOneWidget);
    expect(find.text('+ 9 more'), findsOneWidget);
    await t.tap(find.byKey(const Key('install-dialog-install')));
    await _settle(t);
    expect(sent, isEmpty); // nothing changed from the defaults
    expect(result, isTrue);
  });

  testWidgets('quiet plugin install: a refused value keeps the dialog open with the message', (t) async {
    await _show(
      t,
      (c) => showPluginInstallDialog(
        c,
        pluginName: 'Files (server)',
        targetName: 'Home server',
        isThisDevice: false,
        settings: _settings(),
        onInstall: (_) async => throw const PluginSettingsException('That folder is not allowed.'),
      ),
    );
    await t.tap(find.byKey(const Key('install-dialog-install')));
    await _settle(t);
    expect(find.byKey(const Key('install-dialog-message')), findsOneWidget);
    expect(find.text('That folder is not allowed.'), findsOneWidget);
  });

  testWidgets('quiet plugin update: lists the changes, the blocked version, and Update returns true', (t) async {
    bool? go;
    await _show(t, (c) async => go = await showPluginUpdateSheet(c, plugin: _filesServer, update: _update));
    expect(find.text("What's new in Files (server)"), findsOneWidget);
    expect(find.textContaining('v1.2.0 is available but not usable here', findRichText: true), findsOneWidget);
    await t.tap(find.byKey(const Key('update-sheet-update')));
    await _settle(t);
    expect(go, isTrue);
  });

  testWidgets('quiet terminal: the switch-off answer offers the owner switch, which turns it on', (t) async {
    final api = _TerminalApi();
    await _show(
      t,
      (c) => openTerminal(c, api: api, devices: () => [_device('srv', 'Home server')], thisDeviceId: 'desk'),
    );
    await t.enterText(find.byKey(const ValueKey('terminal-password')), 'pw');
    await t.tap(find.byKey(const ValueKey('terminal-open')));
    await t.pump(const Duration(milliseconds: 200));
    expect(api.opens, ['srv']);
    expect(find.byKey(const ValueKey('terminal-turn-on')), findsOneWidget);
    await t.tap(find.byKey(const ValueKey('terminal-turn-on')));
    await t.pump(const Duration(milliseconds: 200));
    expect(api.switchOn, isTrue);
    expect(find.byKey(const ValueKey('terminal-turn-on')), findsNothing);
    // Next try: the plain refusal is shown as text.
    await t.tap(find.byKey(const ValueKey('terminal-open')));
    await t.pump(const Duration(milliseconds: 200));
    expect(find.text('Wrong password.'), findsOneWidget);
  });

  testWidgets('quiet agent recovery: each button returns its choice, the goal is quoted', (t) async {
    for (final (key, choice) in [
      ('agent-recovery-continue', RecoveryChoice.keepGoing),
      ('agent-recovery-stop', RecoveryChoice.stop),
    ]) {
      RecoveryChoice? got;
      await _show(t, (c) async => got = await showAgentRecoveryDialog(c, _agent));
      expect(find.text('Agent recovered'), findsOneWidget);
      expect(find.text('Sort the photos from the trip into folders by day'), findsOneWidget);
      await t.tap(find.byKey(Key(key)));
      await _settle(t);
      expect(got, choice);
    }
  });

  testWidgets('quiet failed watch: the saved lines and how long they are kept, Close closes', (t) async {
    await _show(t, _dialogs['watch_failure']!);
    expect(find.byKey(const Key('saved-lines')), findsOneWidget);
    expect(find.textContaining('Kept on the server until 14 Dec, 02:14'), findsOneWidget);
    await t.tap(find.byKey(const Key('saved-close')));
    await _settle(t);
    expect(find.byKey(const Key('saved-lines')), findsNothing);
  });

  testWidgets('quiet file chooser: a tapped file is ticked, Choose returns it, crumbs go back up', (t) async {
    PickedFile? picked;
    await _show(t, (c) async => picked = await showAccessibleFilePicker(c, policy: _policy(), lister: _lister));
    // A place the Files plugin does not allow is listed locked and cannot be opened.
    expect(find.byKey(const Key('locked-/home/me/Downloads')), findsOneWidget);
    await _intoReports(t);
    expect(picked, isNull); // choosing is a separate step
    expect(find.text('Choose Q3 review.pdf'), findsOneWidget);
    await t.tap(find.byKey(const Key('picker-crumb-1')));
    await t.pump(const Duration(milliseconds: 200));
    expect(find.byKey(const Key('open-/home/me/Documents/Reports')), findsOneWidget);
    await t.tap(find.byKey(const Key('open-/home/me/Documents/Reports')));
    await t.pump(const Duration(milliseconds: 200));
    await t.tap(find.byKey(const Key('open-/home/me/Documents/Reports/Budget 2027.xlsx')));
    await t.pump(const Duration(milliseconds: 200));
    await t.tap(find.byKey(const Key('picker-choose')));
    await _settle(t);
    expect(picked?.path, '/home/me/Documents/Reports/Budget 2027.xlsx');
    expect(picked?.size, 325632);
  });
}
