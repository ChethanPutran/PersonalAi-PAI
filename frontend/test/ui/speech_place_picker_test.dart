// "Where PAI listens" (PAI-FE-011 looks, both): the default, the models here, the models to download, and a failure.
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/testing.dart';
import 'package:http/http.dart' as http;
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/services/voice/device/speech_models.dart';
import 'package:pai_mobile/services/voice/server_voices.dart';
import 'package:pai_mobile/services/voice/voice_events.dart' show SpeechPlace;
import 'package:pai_mobile/ui/theme/theme.dart';
import 'package:pai_mobile/ui/voice/speech_place_picker.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../voice/fakes.dart' show FakePlayer;
import 'golden_harness.dart';

const _body = 'weights';

SpeechModel _model(String id, String label) => SpeechModel(
  id: id,
  label: label,
  language: 'en',
  arch: 2,
  files: [
    SpeechModelFile(
      name: 'stt/$id/a.ort',
      url: 'https://download.moonshine.ai/$id',
      size: _body.length,
      sha256Hex: '${sha256.convert(utf8.encode(_body))}',
    ),
  ],
);

/// `/voice/voices` with two voices, the second one not downloaded yet.
class _VoiceApi extends ApiClient {
  _VoiceApi({this.status = 200}) : super(baseUrl: 'http://test');
  final int status;
  final saved = <Object?>[];
  int samples = 0;

  Map<String, dynamic> _answer() {
    if (status != 200) throw ApiException(status, null);
    return {
      'can_choose': true,
      'current': saved.isEmpty ? 'af_heart' : saved.last,
      'preview': true,
      'status': 'ready',
      'voices': [
        {'value': 'af_heart', 'label': 'Heart, female, US English', 'installed': true},
        {'value': 'hf_alpha', 'label': 'Alpha, female, Hindi', 'installed': false},
      ],
    };
  }

  @override
  Future<dynamic> get(String path, {Map<String, String>? query}) async => _answer();
  @override
  Future<dynamic> put(String path, Map<String, dynamic> body) async {
    if (status == 200) saved.add(body['voice']);
    return _answer();
  }

  @override
  Future<http.Response> send(http.BaseRequest request) async {
    if (++samples == 1) return http.Response('{"status": "preparing"}', 202);
    final wav = ByteData(144)..setUint32(24, 22050, Endian.little);
    return http.Response.bytes(wav.buffer.asUint8List(), 200);
  }
}

/// The state of another [SpeechModels], which opening the picker does not reload.
class _Frozen extends SpeechModels {
  _Frozen(SpeechModels from) : super(() async => const {}, kind: from.kind, store: from.store, supported: () => true) {
    all = from.all;
    installedIds = from.installedIds;
    missingBytes = from.missingBytes;
    choice = from.choice;
    downloadingId = from.downloadingId;
    progress = from.progress;
  }
  @override
  Future<void> refresh() async {}
}

void main() {
  setUpAll(loadPaiFonts);

  late Directory dir;
  setUp(() {
    SharedPreferences.setMockInitialValues({});
    dir = Directory.systemTemp.createTempSync('speech');
    File('${dir.path}/stt/small/a.ort')
      ..createSync(recursive: true)
      ..writeAsStringSync(_body);
  });
  tearDown(() => dir.deleteSync(recursive: true));

  SpeechModels models({bool supported = true, bool offline = false}) => SpeechModels(
    () async => offline
        ? throw const SocketException('no server')
        : {
            'listening': [_model('small', 'English, small').toJson(), _model('tiny', 'English, tiny').toJson()],
          },
    store: SpeechModelStore(directory: () async => dir, client: MockClient((_) async => http.Response(_body, 200))),
    supported: () => supported,
  );

  /// File work needs real time; the widget test clock stands still during it.
  Future<void> until(WidgetTester tester, bool Function() done) async {
    for (var i = 0; i < 200 && !done(); i++) {
      await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 5)));
      await tester.pump(const Duration(milliseconds: 1));
    }
    expect(done(), isTrue, reason: 'still waiting after 200 steps');
    await tester.pump();
  }

  for (final look in [AppLook.quiet, AppLook.hud]) {
    for (final size in [const Size(360, 740), const Size(1000, 800)]) {
      testWidgets('${look.name} ${size.width.round()}: reuse the model here, download another, go back', (
        tester,
      ) async {
        tester.view
          ..physicalSize = size
          ..devicePixelRatio = 1;
        addTearDown(tester.view.reset);
        var changes = 0;
        final m = models();
        await tester.pumpWidget(
          MaterialApp(
            theme: PaiTheme.light(look: look),
            home: Scaffold(
              body: SingleChildScrollView(
                padding: const EdgeInsets.all(16),
                child: SpeechPlacePicker(models: m, onChanged: () => changes++),
              ),
            ),
          ),
        );
        await until(tester, () => !m.loading && m.all.length == 2);
        expect(find.textContaining('sent to your PAI server'), findsOneWidget);
        expect(find.text('English, small'), findsNothing);

        await tester.tap(find.byKey(const Key('speech-device')));
        await tester.pump();
        expect(find.text('On this device'), findsOneWidget);
        expect(find.text('Can be downloaded'), findsOneWidget);
        expect(changes, 0, reason: 'no model is chosen yet, so the server still listens');

        await tester.tap(find.byKey(const Key('speech-use-small')));
        await until(tester, () => m.choice.model?.id == 'small' && changes == 1);
        expect(find.textContaining('In use'), findsOneWidget);
        expect(changes, 1);

        await tester.tap(find.byKey(const Key('speech-download-tiny')));
        await until(tester, () => m.choice.model?.id == 'tiny' && changes == 2);
        expect(m.choice.model?.id, 'tiny');
        expect(find.text('Can be downloaded'), findsNothing);

        await tester.tap(find.byKey(const Key('speech-server')));
        await until(tester, () => changes == 3);
        expect(find.textContaining('sent to your PAI server'), findsOneWidget);
        expect(m.installedIds, {'small', 'tiny'}, reason: 'going back to the server deletes nothing');
        expect(tester.takeException(), isNull);
      });
    }
  }

  for (final look in [AppLook.quiet, AppLook.hud]) {
    testWidgets('golden ${look.name}', (tester) async {
      final m = models();
      await tester.runAsync(m.refresh);
      m
        ..choice = SpeechChoice(place: SpeechPlace.device, model: m.all.first)
        ..downloadingId = 'tiny'
        ..progress = 0.42;
      await pumpHud(
        tester,
        Scaffold(
          body: Padding(
            padding: const EdgeInsets.all(16),
            child: SpeechPlacePicker(models: _Frozen(m)),
          ),
        ),
        look: look,
      );
      await expectGolden(tester, '${look.name}_speech_place_phone_dark');
    });
  }

  /// Three voices: the English ones share a file, the Hindi one does not.
  SpeechModel voice(String id, String label, String language, {int size = 40000000}) => SpeechModel(
    id: id,
    label: label,
    language: language,
    arch: 0,
    files: [
      SpeechModelFile(
        name: 'stt/small/a.ort', // on this device already
        url: 'https://download.moonshine.ai/shared',
        size: _body.length,
        sha256Hex: '',
      ),
      SpeechModelFile(name: 'tts/$id.ort', url: 'https://download.moonshine.ai/$id', size: size, sha256Hex: ''),
    ],
  );

  SpeechModels voices({bool tooOld = false}) => SpeechModels(
    () async => {
      'listening': <Object>[],
      if (!tooOld)
        'speaking': [
          voice('amy', 'Amy, female, US English (Piper)', 'en-us').toJson(),
          voice('bella', 'Bella, female, US English (Kokoro)', 'en-us', size: 500000).toJson(),
          voice('alpha', 'Alpha, female, Hindi (Kokoro)', 'hi-in').toJson(),
        ],
    },
    kind: SpeechKind.speaking,
    store: SpeechModelStore(directory: () async => dir),
    supported: () => true,
  );

  for (final look in [AppLook.quiet, AppLook.hud]) {
    testWidgets('golden and languages of the voices, ${look.name}', (tester) async {
      final m = voices();
      await tester.runAsync(m.refresh);
      m.choice = SpeechChoice(place: SpeechPlace.device, model: m.all.first);
      m.installedIds = {'amy'};
      await pumpHud(
        tester,
        Scaffold(
          body: Padding(
            padding: const EdgeInsets.all(16),
            child: SpeechPlacePicker(models: _Frozen(m)),
          ),
        ),
        look: look,
      );
      expect(find.text('Where PAI speaks'), findsOneWidget);
      expect(find.textContaining('In use'), findsOneWidget);
      expect(find.textContaining('under 1 MB'), findsOneWidget, reason: 'only what is missing is counted');
      expect(find.text('Alpha'), findsNothing);
      await expectGolden(tester, '${look.name}_voice_place_phone_dark');
      await tester.tap(find.byKey(const Key('voice-language')));
      await tester.pump(const Duration(milliseconds: 500));
      await tester.tap(find.text('Hindi').last);
      await tester.pump(const Duration(milliseconds: 500));
      expect(find.textContaining('Alpha'), findsOneWidget);
      expect(find.textContaining('Bella'), findsNothing);
      expect(tester.takeException(), isNull);
    });
  }

  for (final look in [AppLook.quiet, AppLook.hud]) {
    testWidgets("the server's voice is chosen and played in the app, ${look.name}", (tester) async {
      final api = _VoiceApi();
      final player = FakePlayer();
      final server = ServerVoices(api, player: () => player, retryEvery: Duration.zero);
      final picked = <String>[];
      Widget picker({bool supported = true, bool inCall = false}) => Scaffold(
        body: Padding(
          padding: const EdgeInsets.all(16),
          child: SpeechPlacePicker(
            key: ValueKey((supported, inCall)),
            models: SpeechModels(
              () async => const {'speaking': <Object>[]},
              kind: SpeechKind.speaking,
              store: SpeechModelStore(directory: () async => dir),
              supported: () => supported,
            ),
            serverVoices: server,
            onServerVoice: inCall ? picked.add : null,
          ),
        ),
      );
      await pumpHud(tester, picker(), look: look);
      await until(tester, () => server.available);
      expect(find.text('Heart, female, US English'), findsOneWidget);
      await expectGolden(tester, '${look.name}_server_voice_phone_dark');

      await tester.tap(find.byKey(const Key('server-voice')));
      await tester.pump(const Duration(milliseconds: 500));
      await tester.tap(find.textContaining('Alpha, female, Hindi').last);
      await tester.pump(const Duration(milliseconds: 500));
      await until(tester, () => server.current == 'hf_alpha');
      expect(api.saved, ['hf_alpha']);

      await tester.tap(find.byKey(const Key('server-voice-play')));
      await until(tester, () => player.ends == 1);
      expect(api.samples, 2, reason: 'the first answer was "still preparing"');
      expect(player.configuredRate, 22050);
      expect(player.fed.single, hasLength(100));

      // In a call: no sample over the call's own sound, and the call hears of the choice.
      await pumpHud(tester, picker(inCall: true), look: look);
      await until(tester, () => server.note == null);
      expect(find.byKey(const Key('server-voice-play')), findsNothing);
      await tester.tap(find.byKey(const Key('server-voice')));
      await tester.pump(const Duration(milliseconds: 500));
      await tester.tap(find.text('Heart, female, US English').last);
      await until(tester, () => picked.isNotEmpty);
      expect(picked, ['af_heart']);

      // A device that cannot speak itself still offers the server's voices.
      await tester.pump(const Duration(milliseconds: 500));
      await pumpHud(tester, picker(supported: false), look: look);
      expect(find.byKey(const Key('voice-unsupported')), findsOneWidget);
      expect(find.byKey(const Key('server-voice')), findsOneWidget);
      expect(tester.takeException(), isNull);
    });
  }

  test('a server without voice offers nothing; a refused choice is said', () async {
    final none = ServerVoices(_VoiceApi(status: 503));
    await none.refresh();
    expect((none.available, none.note), (false, null));
    final refused = ServerVoices(_VoiceApi(status: 422));
    expect(await refused.choose('x'), isFalse);
    expect(refused.failed, isTrue);
  });

  test('listening and speaking are chosen apart; a server without voices says so', () async {
    await SpeechChoiceStore.save(SpeechKind.speaking, SpeechChoice(place: SpeechPlace.device, model: _model('v', 'V')));
    expect((await SpeechChoiceStore.load(SpeechKind.listening)).place, SpeechPlace.server);
    expect((await SpeechChoiceStore.load(SpeechKind.speaking)).model?.id, 'v');
    final old = voices(tooOld: true);
    await old.refresh();
    expect(old.error, contains('too old'));
  });

  testWidgets('says so when the device cannot do it, or the list cannot be loaded', (tester) async {
    Widget app(SpeechModels m) => MaterialApp(
      theme: PaiTheme.light(),
      home: Scaffold(
        body: SpeechPlacePicker(key: ObjectKey(m), models: m),
      ),
    );
    await tester.pumpWidget(app(models(supported: false)));
    expect(find.byKey(const Key('speech-unsupported')), findsOneWidget);
    final offline = models(offline: true);
    await tester.pumpWidget(app(offline));
    await until(tester, () => !offline.loading);
    await tester.tap(find.byKey(const Key('speech-device')));
    await tester.pump();
    expect(find.byKey(const Key('speech-error')), findsOneWidget);
    expect(find.text('Retry'), findsOneWidget);
  });
}
