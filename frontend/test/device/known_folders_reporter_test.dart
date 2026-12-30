import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/device/known_folders_reporter.dart';
import 'package:pai_mobile/device/linux_known_folders.dart';

class _Api extends ApiClient {
  _Api() : super(baseUrl: 'http://test', apiPrefix: '/api/v1');
  final posts = <MapEntry<String, Map<String, dynamic>>>[];
  int failures = 0; // fail this many calls first

  @override
  Future<dynamic> post(String path, Map<String, dynamic> body, {Map<String, String>? headers}) async {
    if (failures > 0) {
      failures--;
      throw StateError('boom');
    }
    posts.add(MapEntry(path, body));
    return {'ok': true};
  }
}

class _Store implements KnownFoldersStore {
  String? value;
  @override
  Future<String?> load() async => value;
  @override
  Future<void> save(String fingerprint) async => value = fingerprint;
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  const channel = MethodChannel('pai/known_folders');
  final messenger = TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
  late _Api api;
  late _Store store;
  late Map<String, Object?> answer;
  var reads = 0;

  setUp(() {
    api = _Api();
    store = _Store();
    reads = 0;
    answer = {
      'folders': {'downloads': '/storage/emulated/0/Download', 'root': '/storage/emulated/0', 'bad': 'relative'},
      'volumes': ['/storage/ABCD-1234', 'nope'],
    };
    messenger.setMockMethodCallHandler(channel, (call) async {
      reads++;
      return answer;
    });
  });
  tearDown(() => messenger.setMockMethodCallHandler(channel, null));

  KnownFoldersReporter make({bool android = true, int attempts = 3}) => KnownFoldersReporter(
    api: api,
    deviceId: 'dev-1',
    store: store,
    isAndroid: android,
    attempts: attempts,
    sleep: (_) async {},
  );

  test('builds the body from the channel and drops non-absolute paths', () async {
    expect(await make().report(), isTrue);
    expect(api.posts.single.key, '/devices/dev-1/known-folders');
    expect(api.posts.single.value, {
      'folders': {'downloads': '/storage/emulated/0/Download', 'root': '/storage/emulated/0'},
      'volumes': ['/storage/ABCD-1234'],
    });
  });

  test('sends once, and again only when the folders change', () async {
    final r = make();
    expect(await r.report(), isTrue);
    expect(await r.report(), isFalse);
    expect(api.posts, hasLength(1));
    answer = {
      'folders': {'downloads': '/sdcard/Download'},
      'volumes': <String>[],
    };
    expect(await r.report(), isTrue);
    expect(api.posts, hasLength(2));
    expect(await r.report(force: true), isTrue);
  });

  test('a failure does not throw, is not remembered, and the next call retries', () async {
    api.failures = 3;
    final r = make();
    expect(await r.report(), isFalse);
    expect(store.value, isNull);
    expect(await r.report(), isTrue);
    expect(api.posts, hasLength(1));
  });

  test('retries within one call, bounded', () async {
    api.failures = 2;
    expect(await make().report(), isTrue);
    api.failures = 5;
    store.value = null;
    expect(await make(attempts: 2).report(), isFalse);
  });

  test('is a no-op off Android: nothing read, nothing sent', () async {
    expect(await make(android: false).report(), isFalse);
    expect(reads, 0);
    expect(api.posts, isEmpty);
  });

  group('Linux desktop', () {
    late Directory home;
    setUp(() => home = Directory.systemTemp.createTempSync('pai_home_'));
    tearDown(() => home.deleteSync(recursive: true));

    test('reports its home and the folders that exist', () async {
      Directory('${home.path}/Documents').createSync();
      Directory('${home.path}/Hämtningar').createSync();
      File('${home.path}/.config/user-dirs.dirs')
        ..createSync(recursive: true)
        ..writeAsStringSync('# comment\nXDG_DOWNLOAD_DIR="\$HOME/Hämtningar"\nXDG_MUSIC_DIR="\$HOME/gone"\n');
      final reporter = KnownFoldersReporter(
        api: api,
        deviceId: 'dev-1',
        store: store,
        isAndroid: false,
        readFolders: () => readLinuxKnownFolders(home: home.path),
      );
      expect(await reporter.report(), isTrue);
      expect(reads, 0);
      expect(api.posts.single.value['folders'], {
        'home': home.path,
        'downloads': '${home.path}/Hämtningar',
        'documents': '${home.path}/Documents',
      });
    });

    test('an unknown home reports nothing', () async {
      expect(await readLinuxKnownFolders(home: '/'), isNull);
      expect(await readLinuxKnownFolders(home: '${home.path}/gone'), isNull);
    });
  });

  test('an empty or missing answer sends nothing', () async {
    answer = {'folders': <String, String>{}, 'volumes': <String>[]};
    expect(await make().report(), isFalse);
    messenger.setMockMethodCallHandler(channel, null); // MissingPluginException
    expect(await make().report(), isFalse);
    expect(api.posts, isEmpty);
  });
}
