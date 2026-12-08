import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/transfer/transfer_tracker.dart';
import 'package:pai_mobile/ui/transfers/transfers_screen.dart';

class _Api extends ApiClient {
  _Api() : super(baseUrl: 'http://x', apiPrefix: '/api/v1');
  List<Map<String, dynamic>> rows = [];
  final posts = <String>[];
  @override
  Future<dynamic> get(String path, {Map<String, String>? query}) async => {'transfers': rows};
  @override
  Future<dynamic> post(String path, Map<String, dynamic> body, {Map<String, String>? headers}) async {
    posts.add(path);
    return {};
  }
}

Map<String, dynamic> view(String id, String status, {Map<String, dynamic>? extra}) => {
      'id': id,
      'status': status,
      'filename': 'model.bin',
      'from_name': 'GPU server',
      'to_name': 'Laptop',
      'size': 1048576,
      'created_at': '2026-11-28T12:00:0${id.length}Z',
      ...?extra,
    };

Future<void> _settle(WidgetTester t) async {
  for (var i = 0; i < 5; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

void main() {
  test('formatting', () {
    expect(formatBytes(512), '512 B');
    expect(formatBytes(3.1 * 1024 * 1024), '3.1 MB');
    expect(formatDuration(45), '45 s');
    expect(formatDuration(135), '2 min 15 s');
    expect(formatDuration(4800), '80 min');
    expect(formatDuration(7500), '2 h 5 min');
  });

  test('the tracker keeps the latest view per transfer from live frames, newest first, and counts the active ones', () {
    final t = TransferTracker(api: _Api());
    var notified = 0;
    t.addListener(() => notified++);
    t.apply(view('a', 'uploading', extra: {'percent': 10}));
    t.apply(view('bb', 'done'));
    t.apply(view('a', 'downloading', extra: {'percent': 60}));      // an update replaces, never duplicates
    t.apply('garbage');
    t.apply({'no': 'id'});
    expect(t.transfers.length, 2);
    expect(t.transfers.first['id'], 'bb');
    expect(t.transfers.firstWhere((x) => x['id'] == 'a')['percent'], 60);
    expect(t.activeCount, 1);
    expect(t.anyActive, isTrue);
    expect(notified, 3);
  });

  testWidgets('the screen shows progress, speed, time left and elapsed, and Cancel stops a running transfer', (tester) async {
    final api = _Api();
    api.rows = [
      view('a', 'uploading', extra: {'percent': 42.0, 'speed_bps': 3250000, 'eta_seconds': 40, 'elapsed_seconds': 12.0}),
      view('bb', 'done', extra: {'elapsed_seconds': 312.0, 'saved_as': '/home/me/PAI Transfers/model.bin'}),
      view('ccc', 'failed', extra: {'error': 'the destination is read-only'}),
    ];
    final tracker = TransferTracker(api: api);
    await tester.pumpWidget(MaterialApp(theme: ThemeData.dark(), home: TransfersScreen(tracker: tracker, fallbackPoll: const Duration(hours: 1))));
    await _settle(tester);
    expect(find.text('GPU server → Laptop'), findsNWidgets(3));
    expect(find.textContaining('42%'), findsOneWidget);
    expect(find.textContaining('3.1 MB/s'), findsOneWidget);
    expect(find.textContaining('about 40 s left'), findsOneWidget);
    expect(find.textContaining('12 s so far'), findsOneWidget);
    expect(find.textContaining('took 5 min 12 s'), findsOneWidget);
    expect(find.textContaining('Saved as /home/me/PAI Transfers/model.bin'), findsOneWidget);
    expect(find.text('the destination is read-only'), findsOneWidget);
    expect(find.byKey(const Key('transfer-progress')), findsOneWidget);          // only the running one has a bar
    await tester.tap(find.text('Cancel'));
    await _settle(tester);
    expect(api.posts, ['/transfers/a/cancel']);
  });

  testWidgets('a live frame updates the card without any request', (tester) async {
    final api = _Api();
    final tracker = TransferTracker(api: api);
    await tester.pumpWidget(MaterialApp(theme: ThemeData.dark(), home: TransfersScreen(tracker: tracker, fallbackPoll: const Duration(hours: 1))));
    await _settle(tester);
    expect(find.text('No transfers yet'), findsOneWidget);
    tracker.apply(view('a', 'downloading', extra: {'percent': 75.0, 'speed_bps': 1048576, 'eta_seconds': 5, 'elapsed_seconds': 20.0}));
    await _settle(tester);
    expect(find.textContaining('75%'), findsOneWidget);
    expect(find.textContaining('about 5 s left'), findsOneWidget);
    tracker.apply(view('a', 'done', extra: {'elapsed_seconds': 25.0}));
    await _settle(tester);
    expect(find.text('Arrived'), findsOneWidget);
    expect(find.byKey(const Key('transfer-progress')), findsNothing);
  });

  testWidgets('Send a file: browse, pick an online device, Send posts the transfer; offline devices cannot be chosen', (tester) async {
    final api = _Api();
    final bodies = <Map<String, dynamic>>[];
    final posting = _PostingApi(bodies);
    DeviceInfo dev(String id, String name, {required bool online}) => DeviceInfo(
        id: id, name: name, appVersion: '1', runtimeVersion: '1', platform: 'linux', osVersion: '1',
        architecture: 'x64', deviceType: 'desktop', status: online ? 'online' : 'offline', connected: online);
    final devices = [dev('me', 'This phone', online: true), dev('lap', 'Laptop', online: true), dev('old', 'Old', online: false)];
    await tester.pumpWidget(MaterialApp(
      theme: ThemeData.dark(),
      home: TransfersScreen(
        tracker: TransferTracker(api: posting),
        fallbackPoll: const Duration(hours: 1),
        devices: () => devices,
        thisDeviceId: 'me',
        pickFile: () async => const PickedFile('/home/me/model.bin', 'model.bin', 2048),
      ),
    ));
    await _settle(tester);
    expect(find.byKey(const Key('send-to-me')), findsNothing);            // never offered to itself
    FilledButton go() => tester.widget<FilledButton>(find.byKey(const Key('send-go')));
    expect(go().onPressed, isNull);                                      // nothing chosen yet

    await tester.tap(find.byKey(const Key('send-browse')));
    await _settle(tester);
    expect(find.text('model.bin'), findsOneWidget);
    await tester.tap(find.byKey(const Key('send-to-old')));              // offline: ignored
    await _settle(tester);
    expect(go().onPressed, isNull);
    await tester.tap(find.byKey(const Key('send-to-lap')));
    await _settle(tester);
    expect(go().onPressed, isNotNull);
    await tester.tap(find.byKey(const Key('send-go')));
    await _settle(tester);
    expect(bodies, [{'to_device': 'lap', 'path': '/home/me/model.bin'}]);
    expect(api.posts, isEmpty);
  });

  testWidgets('Send a file shows the reason when the backend refuses', (tester) async {
    final api = _PostingApi([], fail: ApiException(403, {'detail': 'Laptop does not allow remote use'}));
    final laptop = DeviceInfo(id: 'lap', name: 'Laptop', appVersion: '1', runtimeVersion: '1', platform: 'linux',
        osVersion: '1', architecture: 'x64', deviceType: 'desktop', status: 'online', connected: true);
    await tester.pumpWidget(MaterialApp(
      theme: ThemeData.dark(),
      home: TransfersScreen(
        tracker: TransferTracker(api: api),
        fallbackPoll: const Duration(hours: 1),
        devices: () => [laptop],
        thisDeviceId: 'me',
        pickFile: () async => const PickedFile('/x/a.txt', 'a.txt', 1),
      ),
    ));
    await _settle(tester);
    await tester.tap(find.byKey(const Key('send-browse')));
    await _settle(tester);
    await tester.tap(find.byKey(const Key('send-to-lap')));
    await _settle(tester);
    await tester.tap(find.byKey(const Key('send-go')));
    await _settle(tester);
    expect(find.text('Laptop does not allow remote use'), findsOneWidget);
  });

  group('Send a file: where to save it on the other device', () {
    final laptop = DeviceInfo(id: 'lap', name: 'Laptop', appVersion: '1', runtimeVersion: '1', platform: 'linux',
        osVersion: '1', architecture: 'x64', deviceType: 'desktop', status: 'online', connected: true);

    Future<List<Map<String, dynamic>>> pumpCard(WidgetTester tester, {List<String> folders = const ['~/Documents', '/data/pai']}) async {
      final bodies = <Map<String, dynamic>>[];
      await tester.pumpWidget(MaterialApp(
        theme: ThemeData.dark(),
        home: Scaffold(
          body: SingleChildScrollView(
            child: SendFileCard(
              api: _PostingApi(bodies),
              devices: () => [laptop],
              thisDeviceId: 'me',
              pickFile: () async => const PickedFile('/x/a.txt', 'a.txt', 1),
              loadFolders: (_) async => folders,
            ),
          ),
        ),
      ));
      await _settle(tester);
      await tester.tap(find.byKey(const Key('send-browse')));
      await _settle(tester);
      await tester.tap(find.byKey(const Key('send-to-lap')));
      await _settle(tester);
      return bodies;
    }

    Future<void> chooseFolder(WidgetTester tester, String label) async {
      await tester.tap(find.byKey(const Key('send-folder')));
      await _settle(tester);
      await tester.tap(find.text(label).last);
      await _settle(tester);
    }

    testWidgets('the default folder sends no dest_path', (tester) async {
      final bodies = await pumpCard(tester);
      expect(find.text('Default folder (PAI Transfers)'), findsOneWidget);
      await tester.tap(find.byKey(const Key('send-go')));
      await _settle(tester);
      expect(bodies, [{'to_device': 'lap', 'path': '/x/a.txt'}]);
    });

    testWidgets('an allowed folder of the destination can be chosen and is sent as dest_path', (tester) async {
      final bodies = await pumpCard(tester);
      await chooseFolder(tester, '~/Documents');
      await tester.tap(find.byKey(const Key('send-go')));
      await _settle(tester);
      expect(bodies, [{'to_device': 'lap', 'path': '/x/a.txt', 'dest_path': '~/Documents'}]);
    });

    testWidgets('another location: typed path is sent, a bad one blocks Send with a reason', (tester) async {
      final bodies = await pumpCard(tester, folders: const []);
      await chooseFolder(tester, 'Another location...');
      FilledButton go() => tester.widget<FilledButton>(find.byKey(const Key('send-go')));
      expect(go().onPressed, isNull);                                   // empty

      await tester.enterText(find.byKey(const Key('send-folder-other')), 'Documents');
      await _settle(tester);
      expect(find.textContaining('Use a full path'), findsOneWidget);
      expect(go().onPressed, isNull);

      await tester.enterText(find.byKey(const Key('send-folder-other')), '/home/me/../etc');
      await _settle(tester);
      expect(find.textContaining("must not contain '..'"), findsOneWidget);
      expect(go().onPressed, isNull);

      await tester.enterText(find.byKey(const Key('send-folder-other')), '/home/me/Projects/');
      await _settle(tester);
      expect(go().onPressed, isNotNull);
      await tester.tap(find.byKey(const Key('send-go')));
      await _settle(tester);
      expect(bodies, [{'to_device': 'lap', 'path': '/x/a.txt', 'dest_path': '/home/me/Projects/'}]);
    });

    test('destinationProblem accepts absolute and ~ paths only, never ..', () {
      expect(destinationProblem('/home/me'), isNull);
      expect(destinationProblem('~'), isNull);
      expect(destinationProblem('~/Documents/a.txt'), isNull);
      expect(destinationProblem(''), isNotNull);
      expect(destinationProblem('relative/dir'), isNotNull);
      expect(destinationProblem('~other/x'), isNotNull);
      expect(destinationProblem('/a/../b'), isNotNull);
    });
  });

  testWidgets(
    'History lists finished transfers apart from running ones, labelled Sent / Received, with filters',
    (tester) async {
      final api = _Api();
      api.rows = [
        view(
          'a',
          'uploading',
          extra: {'percent': 10.0, 'from_device': 'me', 'to_device': 'lap'},
        ),
        view(
          'bb',
          'done',
          extra: {
            'from_device': 'me',
            'to_device': 'lap',
            'filename': 'sent.txt',
          },
        ),
        view(
          'ccc',
          'done',
          extra: {
            'from_device': 'lap',
            'to_device': 'me',
            'filename': 'got.txt',
          },
        ),
        view(
          'dddd',
          'failed',
          extra: {
            'from_device': 'lap',
            'to_device': 'me',
            'filename': 'bad.txt',
            'error': 'nope',
          },
        ),
      ];
      await tester.pumpWidget(
        MaterialApp(
          theme: ThemeData.dark(),
          home: TransfersScreen(
            tracker: TransferTracker(api: api),
            fallbackPoll: const Duration(hours: 1),
            thisDeviceId: 'me',
          ),
        ),
      );
      await _settle(tester);
      expect(find.text('In progress (1)'), findsOneWidget);
      expect(find.text('History (3)'), findsOneWidget);
      expect(find.text('Sent · GPU server → Laptop'), findsNWidgets(2));
      expect(find.text('Received · GPU server → Laptop'), findsNWidgets(2));

      await tester.tap(find.byKey(const Key('history-filter-received')));
      await _settle(tester);
      expect(find.text('Received · GPU server → Laptop'), findsNWidgets(2));
      expect(
        find.text('Sent · GPU server → Laptop'),
        findsOneWidget,
      ); // only the running one is left

      await tester.tap(find.byKey(const Key('history-filter-failed')));
      await _settle(tester);
      expect(find.text('nope'), findsOneWidget);
      expect(find.text('Arrived'), findsNothing);
    },
  );

  testWidgets(
    'Get a file: pick the other device, type its path, choose where to save it here; posts from_device and to_device',
    (tester) async {
      final bodies = <Map<String, dynamic>>[];
      DeviceInfo dev(String id, String name) => DeviceInfo(
        id: id,
        name: name,
        appVersion: '1',
        runtimeVersion: '1',
        platform: 'linux',
        osVersion: '1',
        architecture: 'x64',
        deviceType: 'desktop',
        status: 'online',
        connected: true,
      );
      final asked = <String>[];
      await tester.pumpWidget(
        MaterialApp(
          theme: ThemeData.dark(),
          home: Scaffold(
            body: SingleChildScrollView(
              child: SendFileCard(
                api: _PostingApi(bodies),
                devices: () => [dev('me', 'This laptop'), dev('srv', 'Server')],
                thisDeviceId: 'me',
                pickFile: () async => null,
                loadFolders: (d) async {
                  asked.add(d.id);
                  return ['~/Documents'];
                },
              ),
            ),
          ),
        ),
      );
      await _settle(tester);
      await tester.tap(find.text('Get'));
      await _settle(tester);
      expect(asked, ['me']); // "Save in" lists THIS device's folders
      FilledButton go() =>
          tester.widget<FilledButton>(find.byKey(const Key('send-go')));
      expect(go().onPressed, isNull);
      await tester.tap(find.byKey(const Key('send-to-srv')));
      await tester.enterText(
        find.byKey(const Key('get-remote-path')),
        'relative/x',
      );
      await _settle(tester);
      expect(go().onPressed, isNull); // not a full path
      await tester.enterText(
        find.byKey(const Key('get-remote-path')),
        '/data/model.bin',
      );
      await _settle(tester);
      await tester.tap(find.byKey(const Key('send-folder')));
      await _settle(tester);
      await tester.tap(find.text('~/Documents').last);
      await _settle(tester);
      await tester.tap(find.byKey(const Key('send-go')));
      await _settle(tester);
      expect(bodies, [
        {
          'from_device': 'srv',
          'to_device': 'me',
          'path': '/data/model.bin',
          'dest_path': '~/Documents',
        },
      ]);
    },
  );
}

class _PostingApi extends _Api {
  _PostingApi(this.bodies, {this.fail});
  final List<Map<String, dynamic>> bodies;
  final ApiException? fail;
  @override
  Future<dynamic> post(String path, Map<String, dynamic> body, {Map<String, String>? headers}) async {
    if (path == '/transfers') {
      if (fail != null) throw fail!;
      bodies.add(body);
    }
    return {};
  }
}
