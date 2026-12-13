import 'dart:typed_data';

import 'package:flutter/services.dart';
import 'package:flutter_dotenv/flutter_dotenv.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/config/app_env.dart';

/// Serves [content] as the `.env` asset (null = the asset is missing).
void _serveEnv(String? content) {
  rootBundle.evict('.env'); // the bundle caches an asset by name
  TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMessageHandler('flutter/assets', (message) async {
    if (content == null) return null;
    final bytes = Uint8List.fromList(content.codeUnits);
    return ByteData.sublistView(bytes);
  });
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  tearDown(() {
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMessageHandler('flutter/assets', null);
  });

  test('an empty .env (what release builds bundle) does not stop the app starting', () async {
    _serveEnv('');
    await loadAppEnv();
    expect(dotenv.env, isEmpty);
  });

  test('a missing .env does not stop the app starting either', () async {
    _serveEnv(null);
    await loadAppEnv();
    expect(dotenv.env, isEmpty);
  });

  test('a filled .env is still read', () async {
    _serveEnv('A=1\n');
    await loadAppEnv();
    expect(dotenv.env['A'], '1');
  });

  test('guard: the plain load() throws on an empty file, which is why loadAppEnv exists', () async {
    _serveEnv('');
    await expectLater(dotenv.load(), throwsA(isA<EmptyEnvFileError>()));
  });
}
