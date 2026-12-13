import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart' as crypto;
import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/updates/update_download.dart';
import 'package:pai_mobile/updates/update_errors.dart';

Matcher failsWith(String code) => throwsA(isA<UpdateException>().having((e) => e.code, 'code', code));

/// A scripted network: [handler] gets the requested URL and headers and returns status, headers and body.
class _FakeAdapter implements HttpClientAdapter {
  _FakeAdapter(this.handler);

  final ({int status, Map<String, String> headers, List<int> body}) Function(Uri url, Map<String, dynamic> headers)
  handler;
  final List<Uri> requested = [];
  final List<Map<String, dynamic>> requestHeaders = [];

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) async {
    requested.add(options.uri);
    requestHeaders.add(Map<String, dynamic>.from(options.headers));
    final r = handler(options.uri, options.headers);
    return ResponseBody(
      Stream<Uint8List>.value(Uint8List.fromList(r.body)),
      r.status,
      headers: {
        for (final e in r.headers.entries) e.key: [e.value],
      },
    );
  }

  @override
  void close({bool force = false}) {}
}

UpdateHttp makeHttp(_FakeAdapter adapter) {
  final dio = Dio()..httpClientAdapter = adapter;
  return UpdateHttp(dio: dio, attempts: 2, sleep: (_) async {});
}

String sha(List<int> b) => crypto.sha256.convert(b).toString();

void main() {
  group('checkUpdateUrl', () {
    test('accepts the allow-listed https hosts', () {
      for (final h in kAllowedUpdateHosts) {
        checkUpdateUrl('https://$h/some/path.apk');
      }
    });

    test('refuses http, other hosts, look-alikes, credentials and junk', () {
      for (final u in [
        'http://github.com/a.apk',
        'https://evil.example/a.apk',
        'https://github.com.evil.example/a.apk',
        'https://notgithub.com/a.apk',
        'https://github.com@evil.example/a.apk',
        'https://user:pw@github.com/a.apk',
        'ftp://github.com/a.apk',
        'file:///etc/passwd',
        '//github.com/a.apk',
        '',
      ]) {
        expect(() => checkUpdateUrl(u), failsWith(UpdateException.downloadFailed), reason: u);
      }
    });

    test('host comparison ignores case', () {
      checkUpdateUrl('https://GitHub.com/a.apk');
    });
  });

  test('resolveRedirect handles absolute and relative locations', () {
    expect(
      resolveRedirect('https://github.com/a/b', 'https://objects.githubusercontent.com/x?y=1'),
      'https://objects.githubusercontent.com/x?y=1',
    );
    expect(resolveRedirect('https://github.com/a/b', '/c/d'), 'https://github.com/c/d');
    expect(resolveRedirect('https://github.com/a/b', 'http://evil.example/'), 'http://evil.example/');
  });

  group('verifyFileIntegrity', () {
    late Directory dir;
    setUp(() => dir = Directory.systemTemp.createTempSync('pai_upd_test'));
    tearDown(() => dir.deleteSync(recursive: true));

    test('exact size and sha256 pass; either mismatch fails', () async {
      final bytes = utf8.encode('hello update');
      final f = File('${dir.path}/a.bin')..writeAsBytesSync(bytes);
      await verifyFileIntegrity(f, sha256: sha(bytes), size: bytes.length);
      await expectLater(
        verifyFileIntegrity(f, sha256: sha(bytes), size: bytes.length + 1),
        failsWith(UpdateException.integrityFailed),
      );
      await expectLater(
        verifyFileIntegrity(f, sha256: sha(utf8.encode('other')), size: bytes.length),
        failsWith(UpdateException.integrityFailed),
      );
    });

    test('sha256OfFile matches the in-memory digest', () async {
      final bytes = List<int>.generate(300000, (i) => i % 251);
      final f = File('${dir.path}/b.bin')..writeAsBytesSync(bytes);
      expect(await sha256OfFile(f), sha(bytes));
    });
  });

  group('UpdateHttp.downloadFile', () {
    late Directory dir;
    setUp(() => dir = Directory.systemTemp.createTempSync('pai_upd_dl'));
    tearDown(() => dir.deleteSync(recursive: true));

    final body = List<int>.generate(5000, (i) => (i * 7) % 256);
    const start = 'https://github.com/o/r/releases/download/v1/pai.apk';

    test('follows allow-listed redirects and verifies', () async {
      final adapter = _FakeAdapter((url, h) {
        if (url.host == 'github.com') {
          return (status: 302, headers: {'location': 'https://objects.githubusercontent.com/blob/1'}, body: <int>[]);
        }
        return (status: 200, headers: <String, String>{}, body: body);
      });
      final dest = File('${dir.path}/pai.apk');
      await makeHttp(adapter).downloadFile(url: start, dest: dest, size: body.length, sha256: sha(body));
      expect(dest.readAsBytesSync(), body);
      expect(File('${dest.path}.part').existsSync(), isFalse);
      expect(adapter.requested.map((u) => u.host), ['github.com', 'objects.githubusercontent.com']);
    });

    test('a redirect to a host outside the allow-list is refused before it is requested', () async {
      final adapter = _FakeAdapter(
        (url, h) => (status: 302, headers: {'location': 'https://evil.example/pai.apk'}, body: <int>[]),
      );
      final dest = File('${dir.path}/pai.apk');
      await expectLater(
        makeHttp(adapter).downloadFile(url: start, dest: dest, size: body.length, sha256: sha(body)),
        failsWith(UpdateException.downloadFailed),
      );
      expect(adapter.requested.map((u) => u.host), ['github.com']);
      expect(dest.existsSync(), isFalse);
    });

    test('a redirect downgrade to http is refused', () async {
      final adapter = _FakeAdapter(
        (url, h) => (status: 302, headers: {'location': 'http://github.com/pai.apk'}, body: <int>[]),
      );
      await expectLater(
        makeHttp(
          adapter,
        ).downloadFile(url: start, dest: File('${dir.path}/pai.apk'), size: body.length, sha256: sha(body)),
        failsWith(UpdateException.downloadFailed),
      );
    });

    test('too many redirects', () async {
      final adapter = _FakeAdapter(
        (url, h) => (status: 302, headers: {'location': 'https://github.com/loop'}, body: <int>[]),
      );
      await expectLater(
        makeHttp(
          adapter,
        ).downloadFile(url: start, dest: File('${dir.path}/pai.apk'), size: body.length, sha256: sha(body)),
        failsWith(UpdateException.downloadFailed),
      );
      expect(adapter.requested.length, kMaxRedirects + 1);
    });

    test('a body larger than the SIGNED size aborts and leaves no partial file', () async {
      final big = [...body, ...List<int>.filled(100, 1)];
      final adapter = _FakeAdapter((url, h) => (status: 200, headers: <String, String>{}, body: big));
      final dest = File('${dir.path}/pai.apk');
      await expectLater(
        makeHttp(adapter).downloadFile(url: start, dest: dest, size: body.length, sha256: sha(body)),
        failsWith(UpdateException.downloadFailed),
      );
      expect(dest.existsSync(), isFalse);
      expect(File('${dest.path}.part').existsSync(), isFalse);
    });

    test('wrong content: sha256 mismatch deletes the file and reports integrity_failed', () async {
      final evil = List<int>.filled(body.length, 9);
      final adapter = _FakeAdapter((url, h) => (status: 200, headers: <String, String>{}, body: evil));
      final dest = File('${dir.path}/pai.apk');
      await expectLater(
        makeHttp(adapter).downloadFile(url: start, dest: dest, size: body.length, sha256: sha(body)),
        failsWith(UpdateException.integrityFailed),
      );
      expect(dest.existsSync(), isFalse);
      expect(File('${dest.path}.part').existsSync(), isFalse);
    });

    test('too few bytes is an incomplete download, never installed', () async {
      final adapter = _FakeAdapter((url, h) => (status: 200, headers: <String, String>{}, body: body.sublist(0, 100)));
      final dest = File('${dir.path}/pai.apk');
      await expectLater(
        makeHttp(adapter).downloadFile(url: start, dest: dest, size: body.length, sha256: sha(body)),
        failsWith(UpdateException.downloadFailed),
      );
      expect(dest.existsSync(), isFalse);
    });

    test('resumes a .part file with a Range request', () async {
      final dest = File('${dir.path}/pai.apk');
      File('${dest.path}.part').writeAsBytesSync(body.sublist(0, 2000));
      final adapter = _FakeAdapter((url, h) {
        expect(h['Range'], 'bytes=2000-');
        return (status: 206, headers: {'content-range': 'bytes 2000-4999/5000'}, body: body.sublist(2000));
      });
      await makeHttp(adapter).downloadFile(url: start, dest: dest, size: body.length, sha256: sha(body));
      expect(dest.readAsBytesSync(), body);
    });

    test('a server that ignores Range (200) makes the download start over', () async {
      final dest = File('${dir.path}/pai.apk');
      File('${dest.path}.part').writeAsBytesSync(List<int>.filled(2000, 3));
      final adapter = _FakeAdapter((url, h) => (status: 200, headers: <String, String>{}, body: body));
      await makeHttp(adapter).downloadFile(url: start, dest: dest, size: body.length, sha256: sha(body));
      expect(dest.readAsBytesSync(), body);
    });

    test('transient 503 is retried, then succeeds', () async {
      var calls = 0;
      final adapter = _FakeAdapter((url, h) {
        calls++;
        if (calls == 1) return (status: 503, headers: <String, String>{}, body: <int>[]);
        return (status: 200, headers: <String, String>{}, body: body);
      });
      final dest = File('${dir.path}/pai.apk');
      await makeHttp(adapter).downloadFile(url: start, dest: dest, size: body.length, sha256: sha(body));
      expect(calls, 2);
    });

    test('the allow-list is checked before anything is requested', () async {
      final adapter = _FakeAdapter((url, h) => (status: 200, headers: <String, String>{}, body: body));
      await expectLater(
        makeHttp(adapter).downloadFile(
          url: 'https://evil.example/pai.apk',
          dest: File('${dir.path}/pai.apk'),
          size: body.length,
          sha256: sha(body),
        ),
        failsWith(UpdateException.downloadFailed),
      );
      expect(adapter.requested, isEmpty);
    });

    test('no Authorization header is ever sent', () async {
      final adapter = _FakeAdapter((url, h) => (status: 200, headers: <String, String>{}, body: body));
      await makeHttp(
        adapter,
      ).downloadFile(url: start, dest: File('${dir.path}/pai.apk'), size: body.length, sha256: sha(body));
      for (final h in adapter.requestHeaders) {
        expect(h.keys.map((k) => k.toLowerCase()), isNot(contains('authorization')));
      }
    });
  });

  group('UpdateHttp.fetchBytes', () {
    test('404 is null; 200 returns the bytes; oversize is refused', () async {
      final ok = _FakeAdapter((url, h) => (status: 200, headers: <String, String>{}, body: [1, 2, 3]));
      expect(await makeHttp(ok).fetchBytes('https://github.com/m.json'), [1, 2, 3]);

      final missing = _FakeAdapter((url, h) => (status: 404, headers: <String, String>{}, body: <int>[]));
      expect(await makeHttp(missing).fetchBytes('https://github.com/m.json'), isNull);

      await expectLater(
        makeHttp(ok).fetchBytes('https://github.com/m.json', maxBytes: 2),
        failsWith(UpdateException.badManifest),
      );
      await expectLater(makeHttp(ok).fetchBytes('http://github.com/m.json'), failsWith(UpdateException.downloadFailed));
    });
  });
}
