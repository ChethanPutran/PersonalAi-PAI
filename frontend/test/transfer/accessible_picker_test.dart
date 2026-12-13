import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/transfer/transfer_policy.dart';
import 'package:pai_mobile/ui/transfers/accessible_file_picker.dart';
import 'package:pai_mobile/ui/transfers/transfers_screen.dart';

TransferPolicy policy({Map<String, dynamic>? config, bool installed = true}) => TransferPolicy(
  config: () async => config,
  filesInstalled: () => installed,
  isAndroid: false,
  home: '/home/me',
  appRoots: () async => const [],
  canonicalize: (p) => p,
);

Future<void> settle(WidgetTester t) async {
  for (var i = 0; i < 5; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

class _Api extends ApiClient {
  _Api() : super(baseUrl: 'http://x', apiPrefix: '/api/v1');
}

void main() {
  final fs = <String, List<FsEntry>>{
    '/home/me/Documents': [
      const FsEntry('/home/me/Documents/notes.txt', isDir: false, size: 2048),
      const FsEntry('/home/me/Documents/private', isDir: true),
    ],
  };
  Future<List<FsEntry>> lister(String d) async => fs[d] ?? const [];

  testWidgets('the top level lists allowed folders open and everything else locked with the reason', (t) async {
    final p = policy(
      config: {
        'allowedPaths': ['~/Documents'],
        'deniedPaths': ['~/Documents/private'],
      },
    );
    await t.pumpWidget(
      MaterialApp(
        home: AccessibleFilePicker(policy: p, lister: lister),
      ),
    );
    await settle(t);
    expect(find.byKey(const Key('open-/home/me/Documents')), findsOneWidget);
    // Home folders that were not allowed are still there, locked, and cannot be opened.
    final downloads = find.byKey(const Key('locked-/home/me/Downloads'));
    expect(downloads, findsOneWidget);
    expect(t.widget<ListTile>(downloads).enabled, isFalse);
    expect(
      find.text('that location is not in the folders you allowed in the Files plugin on this device'),
      findsWidgets,
    );
    expect(find.byIcon(Icons.lock_outline), findsWidgets);
    await t.tap(downloads);
    await settle(t);
    expect(find.byKey(const Key('picker-up')), findsNothing); // still the top level
  });

  testWidgets('inside an allowed folder a denied sub-folder is locked and a file can be chosen', (t) async {
    final p = policy(
      config: {
        'allowedPaths': ['~/Documents'],
        'deniedPaths': ['~/Documents/private'],
      },
    );
    PickedFile? picked;
    await t.pumpWidget(
      MaterialApp(
        home: Builder(
          builder: (c) => TextButton(
            onPressed: () async => picked = await showAccessibleFilePicker(c, policy: p, lister: lister),
            child: const Text('open'),
          ),
        ),
      ),
    );
    await t.tap(find.text('open'));
    await settle(t);
    await t.tap(find.byKey(const Key('open-/home/me/Documents')));
    await settle(t);
    expect(t.widget<ListTile>(find.byKey(const Key('locked-/home/me/Documents/private'))).enabled, isFalse);
    expect(find.text('that folder is denied in the Files plugin on this device'), findsOneWidget);
    await t.tap(find.byKey(const Key('open-/home/me/Documents/notes.txt')));
    await settle(t);
    expect(picked?.path, '/home/me/Documents/notes.txt');
    expect(picked?.size, 2048);
  });

  testWidgets('without the Files plugin nothing can be opened and the reason is stated', (t) async {
    await t.pumpWidget(
      MaterialApp(
        home: AccessibleFilePicker(policy: policy(installed: false), lister: lister),
      ),
    );
    await settle(t);
    expect(find.byKey(const Key('picker-no-plugin')), findsOneWidget);
    expect(find.byKey(const Key('open-/home/me/Documents')), findsNothing);
  });

  testWidgets('Save in: allowed folders can be chosen, denied ones are locked, and a read-only device locks them all', (
    t,
  ) async {
    final laptop = DeviceInfo(
      id: 'lap',
      name: 'Laptop',
      appVersion: '1',
      runtimeVersion: '1',
      platform: 'linux',
      osVersion: '1',
      architecture: 'x64',
      deviceType: 'desktop',
      status: 'online',
      connected: true,
    );
    Future<void> pump(FolderAccess access) async {
      await t.pumpWidget(
        MaterialApp(
          theme: ThemeData.dark(),
          home: Scaffold(
            body: SingleChildScrollView(
              child: SendFileCard(
                api: _Api(),
                devices: () => [laptop],
                thisDeviceId: 'me',
                pickFile: () async => const PickedFile('/x/a.txt', 'a.txt', 1),
                loadAccess: (_) async => access,
              ),
            ),
          ),
        ),
      );
      await settle(t);
      await t.tap(find.byKey(const Key('send-browse')));
      await settle(t);
      await t.tap(find.byKey(const Key('send-to-lap')));
      await settle(t);
      await t.tap(find.byKey(const Key('send-folder')));
      await settle(t);
    }

    await pump(const FolderAccess(allowed: ['~/Documents'], denied: ['/data/secret']));
    expect(find.text('~/Documents'), findsWidgets);
    expect(find.text('/data/secret (denied)'), findsOneWidget);
    expect(find.byIcon(Icons.lock_outline), findsOneWidget);
    expect(find.text('Another location...'), findsWidgets);
    await t.tapAt(const Offset(1, 1)); // close the menu
    await t.pumpWidget(const SizedBox());

    await pump(const FolderAccess(allowed: ['~/Documents'], readOnly: true));
    expect(find.text('~/Documents (read-only)'), findsOneWidget);
    expect(find.text('Another location...'), findsNothing);
    await t.tapAt(const Offset(1, 1));
    await t.pumpWidget(const SizedBox());

    await pump(const FolderAccess());
    expect(find.text('No folder allowed yet (Files plugin settings)'), findsOneWidget);
  });
}
