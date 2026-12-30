// "Where PAI listens" (PAI-FE-011 looks, both): the default, the models here, the models to download, and a failure.
import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/testing.dart';
import 'package:http/http.dart' as http;
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/services/voice/device/speech_models.dart';
import 'package:pai_mobile/services/voice/voice_events.dart' show SpeechPlace;
import 'package:pai_mobile/ui/theme/theme.dart';
import 'package:pai_mobile/ui/voice/speech_place_picker.dart';
import 'package:shared_preferences/shared_preferences.dart';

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

/// The state of another [SpeechModels], which opening the picker does not reload.
class _Frozen extends SpeechModels {
  _Frozen(SpeechModels from) : super(() async => const {}, store: from.store, supported: () => true) {
    all = from.all;
    installedIds = from.installedIds;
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
      await tester.pump();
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
        ..choice = ListeningChoice(place: SpeechPlace.device, model: m.all.first)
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
