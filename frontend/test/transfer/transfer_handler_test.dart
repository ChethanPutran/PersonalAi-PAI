import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/transfer/transfer_api.dart';
import 'package:pai_mobile/transfer/transfer_handler.dart';
import 'package:pai_mobile/transfer/transfer_policy.dart';

final Uint8List data = Uint8List.fromList(List.generate(25600, (i) => i % 251));
final String sha = sha256.convert(data).toString();
const tid = 'xfer_0123456789abcdef';

class FakeApi implements TransferApi {
  FakeApi({Uint8List? blob}) : blob = blob ?? data;
  final Uint8List blob;
  final uploaded = BytesBuilder();
  List<dynamic>? begun;
  bool finished = false;
  String? completed;
  String? failed;
  int failChunks = 0;
  int? dropDownloadAfter;
  final downloads = <int>[];

  @override
  Future<Map<String, dynamic>> begin(String t, int size, String sha256, String filename) async {
    begun = [size, sha256, filename];
    return {'received': uploaded.length};
  }

  @override
  Future<Map<String, dynamic>> get(String t) async => {'received': uploaded.length};

  @override
  Future<int> putChunk(String t, int offset, List<int> d) async {
    if (failChunks > 0) {
      failChunks--;
      throw const SocketException('boom');
    }
    expect(offset, uploaded.length);
    uploaded.add(d);
    return uploaded.length;
  }

  @override
  Future<void> finish(String t) async => finished = true;
  @override
  Future<void> complete(String t, String? savedAs) async => completed = savedAs;
  @override
  Future<void> fail(String t, String reason) async => failed = reason;

  @override
  Stream<List<int>> download(String t, {int offset = 0}) async* {
    downloads.add(offset);
    var sent = 0;
    for (var i = offset; i < blob.length; i += 5000) {
      if (dropDownloadAfter != null && sent >= dropDownloadAfter!) {
        dropDownloadAfter = null;
        throw const SocketException('connection dropped');
      }
      yield blob.sublist(i, i + 5000 > blob.length ? blob.length : i + 5000);
      sent += 5000;
    }
  }
}

late Directory home;

TransferHandler makeHandler(
  FakeApi api, {
  Map<String, dynamic>? config,
  int maxBytes = kTransferMaxBytes,
  bool android = false,
  List<String>? appRoots,
  bool filesInstalled = true,
}) {
  return TransferHandler(
    api: api,
    policy: TransferPolicy(
      // A device with the Files plugin and the home folder allowed (transfers have no default-folder fallback).
      config: () async =>
          config ??
          (android
              ? null
              : {
                  'allowedPaths': [home.path],
                }),
      filesInstalled: () => filesInstalled,
      isAndroid: android,
      home: home.path,
      appRoots: () async => appRoots ?? ['${home.path}/PAI Transfers'],
    ),
    defaultDir: () async => '${home.path}/PAI Transfers',
    home: home.path,
    maxBytes: maxBytes,
    isAndroid: android,
    sleep: (_) async {},
  );
}

Map<String, dynamic> recv({String? dest, int? size, String? sha256v, Object? max}) => {
  'type': 'transfer.download',
  'transfer_id': tid,
  'filename': 'model.bin',
  'size': size ?? data.length,
  'sha256': sha256v ?? sha,
  'dest_path': dest,
  'max_bytes': max,
};

/// Pauses the handler (as a `transfer.pause` frame would) after [after] download blocks, or when the upload begins.
class PausingApi extends FakeApi {
  PausingApi({this.after = 2});
  int after;
  late TransferHandler handler;
  String status = 'uploading';
  bool refuseChunks = false;

  Future<void> _pause() => handler.handle({'type': 'transfer.pause', 'transfer_id': tid});

  @override
  Future<Map<String, dynamic>> get(String t) async => {'received': uploaded.length, 'status': status};

  @override
  Future<Map<String, dynamic>> begin(String t, int size, String sha256, String filename) async {
    final r = await super.begin(t, size, sha256, filename);
    if (after == 0) await _pause();
    return r;
  }

  @override
  Future<int> putChunk(String t, int offset, List<int> d) async {
    if (refuseChunks) throw ApiException(409, {'detail': 'transfer is $status'});
    return super.putChunk(t, offset, d);
  }

  @override
  Stream<List<int>> download(String t, {int offset = 0}) async* {
    await for (final b in super.download(t, offset: offset)) {
      yield b;
      after--;
      if (after == 0) await _pause();
    }
  }
}

Map<String, dynamic> send(String path) => {'type': 'transfer.upload', 'transfer_id': tid, 'path': path};

void main() {
  setUp(() => home = Directory.systemTemp.createTempSync('pai_transfer_'));
  tearDown(() => home.deleteSync(recursive: true));

  group('receiving', () {
    test('a file lands in PAI Transfers with the right content and no partial file is left', () async {
      final api = FakeApi();
      await makeHandler(api).handle(recv());
      final f = File('${home.path}/PAI Transfers/model.bin');
      expect(f.readAsBytesSync(), data);
      expect(api.completed, f.path);
      expect(api.failed, isNull);
      expect(Directory('${home.path}/PAI Transfers').listSync().where((e) => e.path.contains('.pai-')), isEmpty);
    });

    test('an existing file is never overwritten', () async {
      Directory('${home.path}/PAI Transfers').createSync();
      File('${home.path}/PAI Transfers/model.bin').writeAsStringSync('precious');
      final api = FakeApi();
      await makeHandler(api).handle(recv());
      expect(File('${home.path}/PAI Transfers/model.bin').readAsStringSync(), 'precious');
      expect(File('${home.path}/PAI Transfers/model (1).bin').readAsBytesSync(), data);
      expect(api.completed, endsWith('model (1).bin'));
    });

    test('a wrong checksum is discarded and reported', () async {
      final api = FakeApi(blob: Uint8List.fromList([...data.sublist(0, data.length - 1), 9]));
      await makeHandler(api).handle(recv());
      expect(api.failed, contains('checksum'));
      expect(api.completed, isNull);
      expect(Directory('${home.path}/PAI Transfers').listSync(), isEmpty);
    });

    test('a dropped connection resumes from what was already written', () async {
      final api = FakeApi()..dropDownloadAfter = 10000;
      await makeHandler(api).handle(recv());
      expect(File('${home.path}/PAI Transfers/model.bin').readAsBytesSync(), data);
      expect(api.downloads.first, 0);
      expect(api.downloads[1], 10000);
    });

    test('destinations: a folder or a file path inside allowed places; system and secret ones are refused', () async {
      Directory('${home.path}/Documents').createSync();
      final a = FakeApi();
      await makeHandler(a).handle(recv(dest: '${home.path}/Documents/'));
      expect(File('${home.path}/Documents/model.bin').existsSync(), isTrue);
      final b = FakeApi();
      await makeHandler(b).handle(recv(dest: '${home.path}/Documents/renamed.bin'));
      expect(File('${home.path}/Documents/renamed.bin').readAsBytesSync(), data);
      for (final bad in ['/etc/cron.d/', '${home.path}/.ssh/', '/proc/']) {
        final c = FakeApi();
        await makeHandler(c).handle(recv(dest: bad));
        expect(c.completed, isNull, reason: bad);
        expect(c.failed, contains('will not save a file there'), reason: bad);
      }
    });

    test('the Files plugin rules apply: allowed folders, and read-only means nothing is written', () async {
      final ok = Directory('${home.path}/inbox')..createSync();
      final cfg = {
        'allowedPaths': [ok.path],
        'deniedPaths': <String>[],
        'readOnly': false,
      };
      final a = FakeApi();
      await makeHandler(a, config: cfg).handle(recv(dest: '${home.path}/elsewhere/'));
      expect(a.completed, isNull);
      expect(a.failed, isNotNull);
      final b = FakeApi();
      await makeHandler(b, config: cfg).handle(recv(dest: '${ok.path}/'));
      expect(b.completed, isNotNull);
      final c = FakeApi();
      await makeHandler(c, config: {...cfg, 'readOnly': true}).handle(recv(dest: '${ok.path}/'));
      expect(c.completed, isNull);
      expect(c.failed, contains('read-only'));
    });

    test(
      'the Files plugin defaults are written with ~: allowed and denied folders are expanded against home',
      () async {
        Directory('${home.path}/Documents').createSync();
        Directory('${home.path}/.config').createSync();
        final cfg = {
          'allowedPaths': ['~/Documents', '~/.config'],
          'deniedPaths': ['~/.config'],
          'readOnly': false,
        };
        final a = FakeApi();
        await makeHandler(a, config: cfg).handle(recv(dest: '${home.path}/Documents/'));
        expect(a.completed, isNotNull, reason: a.failed);
        expect(File('${home.path}/Documents/model.bin').existsSync(), isTrue);
        // a denied "~" folder still shuts a path out, and a folder that is not listed stays refused
        for (final bad in ['${home.path}/.config/', '${home.path}/Downloads/']) {
          final b = FakeApi();
          await makeHandler(b, config: cfg).handle(recv(dest: bad));
          expect(b.completed, isNull, reason: bad);
          expect(b.failed, isNotNull, reason: bad);
        }
      },
    );

    test('too big or invalid transfers are refused before anything is written', () async {
      final a = FakeApi();
      await makeHandler(a, maxBytes: 1000).handle(recv());
      expect(a.failed, contains('larger'));
      final b = FakeApi();
      await makeHandler(b).handle(recv(sha256v: 'short'));
      expect(b.failed, contains('invalid'));
      expect(Directory('${home.path}/PAI Transfers').existsSync(), isFalse);
    });

    test('a phone receives into the PAI folder although the default denied folder contains it', () async {
      final data_ = '${home.path}/Android/data';
      final own = '$data_/com.example.pai_mobile/files';
      Directory(own).createSync(recursive: true);
      final cfg = {
        'allowedPaths': [own],
        'deniedPaths': [data_],
        'readOnly': false,
      };
      Future<FakeApi> receive(String dest, [Map<String, dynamic>? c]) async {
        final api = FakeApi();
        await makeHandler(api, android: true, config: c ?? cfg, appRoots: [own]).handle(recv(dest: dest));
        return api;
      }

      final ok = await receive('$own/PAI Transfers/');
      expect(ok.completed, isNotNull, reason: ok.failed);
      // another app's folder, and PAI's own once the user denies exactly that, stay shut
      expect((await receive('$data_/com.other.app/files/')).failed, contains('denied'));
      final shut = await receive('$own/PAI Transfers/', {
        ...cfg,
        'deniedPaths': [own],
      });
      expect(shut.failed, contains('denied'));
      expect((await receive('$own/PAI Transfers/', {...cfg, 'readOnly': true})).failed, contains('read-only'));
    });

    test('a phone only receives into the PAI app folders unless more were allowed', () async {
      final api = FakeApi();
      await makeHandler(
        api,
        android: true,
        appRoots: ['${home.path}/appfiles'],
      ).handle(recv(dest: '${home.path}/Download/'));
      expect(api.failed, contains('no folder is allowed'));
      final ok = FakeApi();
      Directory('${home.path}/appfiles').createSync();
      await makeHandler(
        ok,
        android: true,
        appRoots: ['${home.path}/appfiles'],
      ).handle(recv(dest: '${home.path}/appfiles/PAI/'));
      expect(ok.completed, isNotNull);
    });
  });

  group('sending', () {
    test('a file is announced with its checksum and sent whole', () async {
      final f = File('${home.path}/runs/model.bin')
        ..createSync(recursive: true)
        ..writeAsBytesSync(data);
      final api = FakeApi();
      await makeHandler(api).handle(send(f.path));
      expect(api.begun, [data.length, sha, 'model.bin']);
      expect(api.uploaded.takeBytes(), data);
      expect(api.finished, isTrue);
      expect(api.failed, isNull);
    });

    test('an upload survives failed chunks and continues where the server got to', () async {
      final f = File('${home.path}/m.bin')..writeAsBytesSync(data);
      final api = FakeApi()..failChunks = 2;
      await makeHandler(api).handle(send(f.path));
      expect(api.uploaded.takeBytes(), data);
      expect(api.finished, isTrue);
    });

    test('files this device must not send are refused', () async {
      Directory('${home.path}/.ssh').createSync();
      File('${home.path}/.ssh/id_rsa').writeAsStringSync('KEY');
      for (final entry in {
        '${home.path}/.ssh/id_rsa': 'secrets',
        '${home.path}/missing.bin': 'does not exist',
        home.path: 'not a regular file',
        '/etc/passwd': 'not allowed',
      }.entries) {
        final api = FakeApi();
        await makeHandler(api).handle(send(entry.key));
        expect(api.failed, contains(entry.value), reason: entry.key);
        expect(api.uploaded.length, 0);
        expect(api.finished, isFalse);
      }
    });

    test('a symlink out of an allowed place is not followed', () async {
      Directory('${home.path}/.ssh').createSync();
      File('${home.path}/.ssh/id_rsa').writeAsStringSync('KEY');
      Link('${home.path}/innocent.txt').createSync('${home.path}/.ssh/id_rsa');
      final api = FakeApi();
      await makeHandler(api).handle(send('${home.path}/innocent.txt'));
      expect(api.failed, contains('secrets'));
      expect(api.uploaded.length, 0);
    });

    test('an oversized file is refused before it is read or sent', () async {
      final f = File('${home.path}/big.bin')..writeAsBytesSync(List.filled(5000, 1));
      final api = FakeApi();
      await makeHandler(api, maxBytes: 1000).handle(send(f.path));
      expect(api.failed, contains('larger'));
      expect(api.begun, isNull);
    });
  });

  test('names are plain and unique targets count up', () {
    expect(cleanName('../../etc/passwd'), 'passwd');
    expect(cleanName('a\u0000b<>.txt'), 'ab.txt');
    expect(cleanName('...'), 'file');
    File('${home.path}/a.txt').writeAsStringSync('x');
    File('${home.path}/a (1).txt').writeAsStringSync('x');
    expect(uniqueTarget(home.path, 'a.txt'), endsWith('a (2).txt'));
    expect(utf8.encode('x'), isNotEmpty);
  });

  group('the Files plugin is required, no default folders', () {
    test('without the plugin nothing is received or sent', () async {
      final a = FakeApi();
      await makeHandler(a, filesInstalled: false).handle(recv());
      expect(a.completed, isNull);
      expect(a.failed, contains('needs the Files plugin'));
      final f = File('${home.path}/a.txt')..writeAsBytesSync(data);
      final b = FakeApi();
      await makeHandler(b, filesInstalled: false).handle(send(f.path));
      expect(b.failed, contains('needs the Files plugin'));
    });

    test('plugin with no allowed folder sends nothing, receives only into PAI\'s inbox', () async {
      final empty = {'allowedPaths': <String>[], 'deniedPaths': <String>[], 'readOnly': false};
      final f = File('${home.path}/a.txt')..writeAsBytesSync(data);
      final a = FakeApi();
      await makeHandler(a, config: empty).handle(send(f.path));
      expect(a.failed, contains('no folder is allowed'));
      final b = FakeApi();
      await makeHandler(b, config: empty).handle(recv(dest: '${home.path}/elsewhere/'));
      expect(b.completed, isNull);
      expect(b.failed, contains('no folder is allowed'));
      final c = FakeApi();
      await makeHandler(c, config: empty).handle(recv());
      expect(c.completed, '${home.path}/PAI Transfers/model.bin');
      final d = FakeApi();
      await makeHandler(d, config: {...empty, 'readOnly': true}).handle(recv());
      expect(d.completed, isNull);
    });
  });

  group('pause and resume', () {
    test('a paused download keeps its partial copy and resumes from it', () async {
      final api = PausingApi(after: 2);
      final h = api.handler = makeHandler(api);
      await h.handle(recv());
      expect(api.failed, isNull);
      expect(api.completed, isNull);
      final parts = Directory('${home.path}/PAI Transfers').listSync().where((e) => e.path.endsWith('.part')).toList();
      expect(parts, hasLength(1));
      final kept = File(parts.single.path).lengthSync();
      expect(kept, inExclusiveRange(0, data.length));
      await h.handle(recv()); // Resume: the server sends the download frame again
      expect(File('${home.path}/PAI Transfers/model.bin').readAsBytesSync(), data);
      expect(api.downloads.last, kept);
      expect(api.failed, isNull);
    });

    test('a paused upload sends nothing more and resumes where the server got to', () async {
      final f = File('${home.path}/m.bin')..writeAsBytesSync(data);
      final api = PausingApi(after: 0);
      final h = api.handler = makeHandler(api);
      await h.handle(send(f.path));
      expect(api.failed, isNull);
      expect(api.finished, isFalse);
      expect(api.uploaded.length, 0);
      api.after = -1;
      await h.handle(send(f.path));
      expect(api.uploaded.takeBytes(), data);
      expect(api.finished, isTrue);
    });

    test('a device that missed the pause frame stops quietly when the server refuses', () async {
      final f = File('${home.path}/m.bin')..writeAsBytesSync(data);
      final api = PausingApi(after: -1)
        ..refuseChunks = true
        ..status = 'paused';
      api.handler = makeHandler(api);
      await api.handler.handle(send(f.path));
      expect(api.failed, isNull);
      expect(api.finished, isFalse);
    });

    test('a refusal that is not a pause still fails the transfer', () async {
      final f = File('${home.path}/m.bin')..writeAsBytesSync(data);
      final api = PausingApi(after: -1)
        ..refuseChunks = true
        ..status = 'cancelled';
      api.handler = makeHandler(api);
      await api.handler.handle(send(f.path));
      expect(api.failed, isNotNull);
    });
  });
}
