import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pai_mobile/services/voice/device/device_listener.dart';
import 'package:pai_mobile/services/voice/device/moonshine_ffi.dart';
import 'package:pai_mobile/services/voice/device/speech_models.dart';
import 'package:pai_mobile/services/voice/device/utterance_tracker.dart';
import 'package:pai_mobile/services/voice/voice_controller.dart';
import 'package:pai_mobile/services/voice/voice_events.dart';
import 'package:pai_mobile/services/voice/voice_socket.dart';
import 'package:pai_mobile/services/voice/voice_tuning.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'fakes.dart';

class FakeListener implements SpeechListener {
  final _events = StreamController<HeardEvent>.broadcast(sync: true);
  final frames = <Uint8List>[];
  int flushes = 0;
  bool closed = false;
  VoicePause? pause;
  void say(HeardEvent e) => _events.add(e);
  @override
  Stream<HeardEvent> get events => _events.stream;
  @override
  void add(Uint8List pcm) => frames.add(pcm);
  @override
  void setPause(VoicePause p) => pause = p;
  @override
  void flush() => flushes++;
  @override
  Future<void> close() async => closed = true;
}

Map<String, Object?> ready({bool device = true}) {
  final e = readyEvent();
  return {
    ...e,
    'capabilities': {...e['capabilities']! as Map<String, Object?>, if (device) 'device_listening': true},
  };
}

class Rig {
  final transports = <FakeTransport>[];
  final listeners = <FakeListener>[];
  final mic = FakeMic();
  final player = FakePlayer();
  Object? openError;
  bool onDevice = true;
  late final VoiceController c = VoiceController(
    socket: VoiceSocket(
      factory: () async {
        transports.add(FakeTransport());
        return transports.last;
      },
      initialBackoff: const Duration(milliseconds: 5),
    ),
    mic: mic,
    player: player,
    pingEvery: const Duration(hours: 1),
    openListener: (_) async {
      if (openError != null) throw openError!;
      if (!onDevice) return null;
      listeners.add(FakeListener());
      return listeners.last;
    },
  );

  FakeTransport get t => transports.last;
  List<Object?> get places => [
    for (final m in t.sentText)
      if (m['type'] == 'session.update') m['listening'],
  ];
  List<Object?> get spoken => [
    for (final m in t.sentText)
      if (m['type'] == 'input.speech') m['text'],
  ];

  Future<void> boot({bool serverSupports = true}) async {
    await c.start();
    await pump();
    t.serverJson(ready(device: serverSupports));
    await pump();
  }
}

void main() {
  final frame = Uint8List(1280);

  group('the call', () {
    test('keeps the audio on the device, shows the words live and sends the finished request', () async {
      final r = Rig();
      await r.boot();
      expect(r.places, ['device']);
      r.mic.frame(frame);
      await pump();
      expect(r.listeners.single.frames, hasLength(1));
      expect(r.t.sentBinary, isEmpty);

      r.listeners.single.say(const HeardPartial('turn off'));
      expect(r.c.captions.lines.single.text, 'turn off');
      expect(r.c.captions.lines.single.live, isTrue);
      expect(r.c.state, VoiceState.listening);
      r.listeners.single.say(const HeardFinal('Turn off the lights.', speechMs: 900, finalizeMs: 700));
      expect(r.t.sentText.last, {
        'type': 'input.speech',
        'text': 'Turn off the lights.',
        'speech_ms': 900,
        'finalize_ms': 700,
      });
      r.t.serverJson({'type': 'transcript.final', 'turn_id': 't1', 'text': 'Turn off the lights.'});
      await pump();
      expect(r.c.captions.lines, hasLength(1), reason: 'the local caption became the final one');
      expect(r.c.captions.lines.single.live, isFalse);
      await r.c.stop();
      expect(r.listeners.single.closed, isTrue);
    });

    test('the server listens by default, and when it is too old to take recognized speech', () async {
      final chosen = Rig()..onDevice = false;
      await chosen.boot();
      final old = Rig();
      await old.boot(serverSupports: false);
      for (final r in [chosen, old]) {
        r.mic.frame(frame);
        await pump();
        expect(r.places, isEmpty);
        expect(r.t.sentBinary, hasLength(1));
        await r.c.stop();
      }
    });

    test('falls back to the server when the device cannot start or cannot keep up', () async {
      final broken = Rig()..openError = const MoonshineException('The speech model is no longer on this device.');
      await broken.boot();
      expect(broken.c.error, contains("PAI's server is listening instead"));

      final slow = Rig();
      await slow.boot();
      slow.listeners.single.say(const ListeningFailed('This device is too slow for the chosen speech model.'));
      await pump();
      expect(slow.places, ['device', 'server']);
      expect(slow.listeners.single.closed, isTrue);
      for (final r in [broken, slow]) {
        r.mic.frame(frame);
        await pump();
        expect(r.t.sentBinary, hasLength(1));
        await r.c.stop();
      }
    });

    test('a reconnect tells the new connection again and keeps the loaded model', () async {
      final r = Rig();
      await r.boot();
      r.t.drop();
      await pump(60);
      expect(r.transports, hasLength(2));
      r.t.serverJson(ready());
      await pump();
      expect(r.places, ['device']);
      expect(r.listeners, hasLength(1));
      await r.c.stop();
    });

    test('changing the choice during a call takes effect at once', () async {
      final r = Rig();
      await r.boot();
      r.onDevice = false;
      await r.c.refreshListening(reopen: true);
      expect(r.places, ['device', 'server']);
      expect(r.listeners.single.closed, isTrue);
      await r.c.stop();
    });

    test('the user can cut in, but PAI does not cut itself off with its own voice', () async {
      final r = Rig();
      await r.boot();
      r.t.serverJson({'type': 'state', 'state': 'speaking'});
      r.t.serverJson({
        'type': 'assistant.text.delta',
        'turn_id': 't',
        'response_id': 'r',
        'delta': 'It is sunny in Bangalore today.',
      });
      await pump();
      r.listeners.single.say(const HeardPartial('sunny in Bangalore'));
      r.listeners.single.say(const HeardFinal('sunny in Bangalore today'));
      expect(r.t.sentTypes, isNot(contains('response.cancel')));
      expect(r.spoken, isEmpty);
      r.listeners.single.say(const HeardPartial('wait stop'));
      expect(r.t.sentTypes, contains('response.cancel'));
      await r.c.stop();
    });

    test('muting finishes what was being said; the pause choice reaches the device', () async {
      final r = Rig();
      await r.boot();
      r.c.setTuning(const VoiceTuning(pause: VoicePause.quick));
      expect(r.listeners.single.pause, VoicePause.quick);
      await r.c.setMuted(true);
      expect(r.listeners.single.flushes, 1);
      await r.c.stop();
    });
  });

  group('end of a request', () {
    HeardLine line(String text, {bool complete = true, int startMs = 0}) =>
        HeardLine(text, startMs: startMs, endMs: startMs + 500, complete: complete);

    void feed(UtteranceTracker t, double level, int ms) {
      for (var i = 0; i < ms; i += 40) {
        t.audio(level, 40);
      }
    }

    test('a breath between two sentences does not end it, the chosen pause does', () {
      final t = UtteranceTracker(VoicePause.normal);
      feed(t, 0.2, 1000);
      t.heard([line('Open the log', complete: false)]);
      expect(t.finished, isFalse);
      feed(t, 0.001, 400);
      t.heard([line('Open the log.')]);
      expect(t.finished, isFalse);
      feed(t, 0.2, 300); // talking again; the recognizer has no words for it yet
      t.heard([line('Open the log.')]);
      expect(t.finished, isFalse);
      feed(t, 0.2, 600);
      feed(t, 0.001, 700);
      t.heard([line('Open the log.'), line('And read it.', startMs: 1400)]);
      expect(t.finished, isTrue);
      expect(t.text, 'Open the log. And read it.');
      expect(t.speechMs, 2320);
    });

    test('a noisy room, a very long request and noise without words', () {
      final noisy = UtteranceTracker(VoicePause.normal);
      feed(noisy, 0.2, 1000);
      noisy.heard([line('Hello there.')]);
      expect(noisy.finished, isFalse);
      feed(noisy, 0.15, 2600);
      noisy.heard([line('Hello there.')]);
      expect(noisy.finished, isTrue);

      final long = UtteranceTracker(VoicePause.relaxed);
      feed(long, 0.2, 30000);
      long.heard([line('and so on', complete: false)]);
      expect(long.finished, isTrue);

      final noise = UtteranceTracker(VoicePause.quick);
      feed(noise, 0.001, 3000);
      noise.heard([line('...')]);
      expect(noise.finished, isFalse);
      expect(noise.text, isEmpty);
    });
  });

  group('models on the device', () {
    late Directory dir;
    final served = <String, List<int>>{};
    var requests = 0;

    SpeechModel model(String id, Map<String, String> files) => SpeechModel(
      id: id,
      label: id,
      language: 'en',
      arch: 2,
      files: [
        for (final e in files.entries)
          SpeechModelFile(
            name: 'stt/${e.key}',
            url: 'https://download.moonshine.ai/${e.key}',
            size: e.value.length,
            sha256Hex: '${sha256.convert(utf8.encode(e.value))}',
          ),
      ],
    );
    final small = model('small', {'small/a.ort': 'small weights', 'shared/words.bin': 'words'});
    final tiny = model('tiny', {'tiny/a.ort': 'tiny', 'shared/words.bin': 'words'});

    SpeechModelStore store() => SpeechModelStore(
      directory: () async => dir,
      client: MockClient((r) async {
        requests++;
        final body = served[r.url.path.substring(1)];
        return body == null ? http.Response('', 404) : http.Response.bytes(body, 200);
      }),
    );

    SpeechModels models() => SpeechModels(
      () async => {
        'library_version': '0',
        'listening': [small.toJson(), tiny.toJson()],
      },
      store: store(),
      supported: () => true,
    );

    setUp(() async {
      SharedPreferences.setMockInitialValues({});
      dir = await Directory.systemTemp.createTemp('speech');
      requests = 0;
      served
        ..clear()
        ..addAll({
          'small/a.ort': utf8.encode('small weights'),
          'tiny/a.ort': utf8.encode('tiny'),
          'shared/words.bin': utf8.encode('words'),
        });
    });
    tearDown(() => dir.delete(recursive: true));

    test('the server is the default; a picked model downloads once and is used again without downloading', () async {
      final m = models();
      await m.refresh();
      expect(m.choice.place, SpeechPlace.server);
      expect(m.onDevice, isEmpty);
      expect(await m.use(m.all.first), isTrue);
      expect(requests, 2);
      expect((await SpeechChoiceStore.load(SpeechKind.listening)).model?.id, 'small');

      await m.setPlace(SpeechPlace.server);
      final later = models(); // the app was restarted
      await later.refresh();
      expect(later.onDevice.map((x) => x.id), ['small']);
      expect(await later.use(later.onDevice.single), isTrue);
      expect(requests, 2);
      expect((await SpeechChoiceStore.load(SpeechKind.listening)).place, SpeechPlace.device);

      expect(await later.use(later.downloadable.single), isTrue);
      expect(requests, 3, reason: 'the file both models use was already here');
    });

    test('a file that does not match its hash is refused and the choice stays', () async {
      served['small/a.ort'] = utf8.encode('other weights');
      final m = models();
      await m.refresh();
      expect(await m.use(m.all.first), isFalse);
      expect(m.error, contains('checksum'));
      expect(m.choice.place, SpeechPlace.server);
      expect(m.onDevice, isEmpty);
      expect(dir.listSync(recursive: true).whereType<File>(), isEmpty);
    });

    test('a stopped download does not change the choice', () async {
      final m = models();
      await m.refresh();
      final use = m.use(m.all.first);
      m.cancelDownload();
      expect(await use, isFalse);
      expect(m.downloadingId, isNull);
      expect(m.error, isNull);
      expect(m.choice.place, SpeechPlace.server);
    });

    test('deleting the model in use returns to the server and keeps what other models need', () async {
      final m = models();
      await m.refresh();
      await m.use(m.all.first);
      await m.use(m.all.last);
      await m.delete(m.all.last);
      expect((await SpeechChoiceStore.load(SpeechKind.listening)).place, SpeechPlace.server);
      expect(m.onDevice.map((x) => x.id), ['small']);
      expect(File('${dir.path}/stt/tiny/a.ort').existsSync(), isFalse);
    });

    test('a model list cannot write outside the folder or download from elsewhere', () {
      Map<String, Object?> file(String name, String url) => {'name': name, 'url': url, 'size': 1, 'sha256': 'x'};
      const host = 'https://download.moonshine.ai';
      expect(() => SpeechModelFile.fromJson(file('../x', '$host/x')), throwsFormatException);
      expect(() => SpeechModelFile.fromJson(file('/etc/x', '$host/x')), throwsFormatException);
      expect(() => SpeechModelFile.fromJson(file('stt/x', 'https://evil.example/x')), throwsFormatException);
      expect(() => SpeechModelFile.fromJson(file('stt/x', 'http://download.moonshine.ai/x')), throwsFormatException);
    });
  });

  // The real library and a real model, when they are on this computer:
  //   PAI_MOONSHINE_LIB=.../libmoonshine.so PAI_MOONSHINE_MODEL=.../tiny-streaming-en PAI_MOONSHINE_WAV=speech-16k.wav
  final lib = Platform.environment['PAI_MOONSHINE_LIB'];
  test('the real library hears a recording in the worker isolate', skip: lib == null, () async {
    final env = Platform.environment;
    final listener = await MoonshineListener.start(
      modelDir: env['PAI_MOONSHINE_MODEL']!,
      arch: 2,
      pause: VoicePause.normal,
      libraryPath: lib,
    );
    final partials = <String>[];
    final done = Completer<HeardEvent>();
    listener.events.listen((e) => e is HeardPartial ? partials.add(e.text) : done.complete(e));
    final wav = await File(env['PAI_MOONSHINE_WAV']!).readAsBytes();
    final audio = Uint8List.fromList([...wav.skip(44), ...Uint8List(16000 * 2 * 2)]);
    for (var i = 0; i + 1280 <= audio.length && !done.isCompleted; i += 1280) {
      listener.add(Uint8List.sublistView(audio, i, i + 1280));
      await Future<void>.delayed(const Duration(milliseconds: 40)); // as fast as a person talks
    }
    final heard = await done.future.timeout(const Duration(seconds: 10));
    expect(heard, isA<HeardFinal>());
    heard as HeardFinal;
    printOnFailure('$partials');
    // ignore: avoid_print
    print(
      'heard "${heard.text}" speech=${heard.speechMs}ms final after ${heard.finalizeMs}ms, ${partials.length} captions',
    );
    expect(heard.text.toLowerCase(), contains('dentist'));
    expect(partials.length, greaterThan(2));
    await listener.close();
  });

  test('a missing model or library is an error, not a crash', skip: lib == null, () async {
    await expectLater(
      MoonshineListener.start(modelDir: '/nowhere', arch: 2, pause: VoicePause.normal, libraryPath: lib),
      throwsA(isA<MoonshineException>()),
    );
    await expectLater(
      MoonshineListener.start(modelDir: '/nowhere', arch: 2, pause: VoicePause.normal, libraryPath: '/nowhere.so'),
      throwsA(isA<MoonshineException>()),
    );
  });
}
