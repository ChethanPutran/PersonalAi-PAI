// This device speaks the replies: order, what counts as heard, cutting in, giving up, and the real library.
import 'dart:async';
import 'dart:io';
import 'dart:isolate';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/services/voice/audio_io.dart' show pcmLevel;
import 'package:pai_mobile/services/voice/device/device_speaker.dart';
import 'package:pai_mobile/services/voice/device/moonshine_ffi.dart';
import 'package:pai_mobile/services/voice/voice_controller.dart';
import 'package:pai_mobile/services/voice/voice_events.dart';
import 'package:pai_mobile/services/voice/voice_socket.dart';

import 'fakes.dart';

class FakeSpeaker implements SpeechSpeaker {
  final _events = StreamController<SpokenEvent>.broadcast(sync: true);
  final jobs = <(int, String)>[];
  int cancels = 0;
  bool closed = false;

  /// [ms] of sound for a job (24 kHz), in one piece.
  void sound(int job, int ms) {
    _events
      ..add(_audio(job, Uint8List(ms * 48), last: false))
      ..add(_audio(job, Uint8List(0), last: true));
  }

  void fail(String why) => _events.add(SpeakingFailed(why));

  static SpokenAudio _audio(int job, Uint8List pcm, {required bool last}) =>
      SpokenAudio(job, TransferableTypedData.fromList([pcm]), sampleRate: last ? 0 : 24000, last: last);

  @override
  Stream<SpokenEvent> get events => _events.stream;
  @override
  void say(int job, String text) => jobs.add((job, text));
  @override
  void cancel() => cancels++;
  @override
  Future<void> close() async => closed = true;
}

/// Plays what it is told to have played.
class ClockPlayer extends FakePlayer {
  int _fedMs = 0;
  int _playedMs = 0;
  void play(int ms) => _playedMs = math.min(_fedMs, _playedMs + ms);
  @override
  Future<void> configure(int sampleRate) async {
    _fedMs = _playedMs = 0; // at once, like the real players: sound may be fed before this returns
    await super.configure(sampleRate);
  }

  @override
  void feed(Uint8List pcm) {
    super.feed(pcm);
    _fedMs += pcm.length ~/ 48;
  }

  @override
  Future<void> flush() async {
    _fedMs = _playedMs = 0;
    await super.flush();
  }

  @override
  int get playedMs => _playedMs;
  @override
  int get bufferedMs => _fedMs - _playedMs;
}

class Rig {
  final transports = <FakeTransport>[];
  final speakers = <FakeSpeaker>[];
  final player = ClockPlayer();
  bool onDevice = true;
  Object? openError;
  late final VoiceController c = VoiceController(
    socket: VoiceSocket(
      factory: () async {
        transports.add(FakeTransport());
        return transports.last;
      },
      initialBackoff: const Duration(milliseconds: 5),
    ),
    mic: FakeMic(),
    player: player,
    pingEvery: const Duration(hours: 1),
    openSpeaker: () async {
      if (openError != null) throw openError!;
      if (!onDevice) return null;
      speakers.add(FakeSpeaker());
      return speakers.last;
    },
  );

  FakeTransport get t => transports.last;
  FakeSpeaker get voice => speakers.last;
  List<Object?> get places => [
    for (final m in t.sentText)
      if (m['type'] == 'session.update') m['speaking'],
  ];
  List<(Object?, Object?, Object?)> get progress => [
    for (final m in t.sentText)
      if (m['type'] == 'output.progress') (m['response_id'], m['begun'], m['done']),
  ];

  Future<void> ready({bool supported = true}) async {
    final e = readyEvent();
    t.serverJson({
      ...e,
      'capabilities': {...e['capabilities']! as Map<String, Object?>, if (supported) 'device_speaking': true},
    });
    await pump();
  }

  Future<void> boot({bool supported = true}) async {
    await c.start();
    await pump();
    await ready(supported: supported);
  }

  Future<void> reply(String id, List<String> pieces, {bool end = true}) async {
    t.serverJson({'type': 'state', 'state': 'thinking'});
    for (final (i, text) in pieces.indexed) {
      t.serverJson({'type': 'assistant.speak', 'response_id': id, 'segment': i, 'text': text});
    }
    if (end) t.serverJson({'type': 'assistant.speak.end', 'response_id': id});
    await pump();
  }

  /// Lets the call's 50 ms clock run.
  Future<void> ticks() => pump(180);
}

void main() {
  test('speaks the pieces in order and says how far it is', () async {
    final r = Rig();
    await r.boot();
    expect(r.places, ['device']);
    await r.reply('r1', ['One.', 'Two.']);
    expect(r.voice.jobs.map((j) => j.$2), ['One.', 'Two.']);
    final first = r.voice.jobs.first.$1;
    r.voice
      ..sound(first, 1000)
      ..sound(first + 1, 1000);
    expect(r.player.configuredRate, 24000);
    await r.ticks();
    expect(r.progress, isEmpty, reason: 'nothing left the speaker yet');

    r.player.play(500);
    await r.ticks();
    expect(r.progress, [('r1', 1, false)]);
    expect(r.c.state, VoiceState.speaking);
    r.player.play(700);
    await r.ticks();
    expect(r.progress.last, ('r1', 2, false));
    r.player.play(5000);
    await r.ticks();
    expect(r.progress.last, ('r1', 2, true));
    expect(r.player.ends, 1);

    await r.reply('r2', ['Three.']);
    r.voice.sound(r.voice.jobs.last.$1, 100);
    r.player.play(100);
    await r.ticks();
    expect(r.progress.last, ('r2', 1, true));
    await r.c.stop();
    expect(r.voice.closed, isTrue);
  });

  test('a piece without anything to pronounce does not hold the reply', () async {
    final r = Rig();
    await r.boot();
    await r.reply('r1', ['...', 'Two.']);
    r.voice
      ..sound(r.voice.jobs.first.$1, 0)
      ..sound(r.voice.jobs.last.$1, 300);
    expect(r.player.configuredRate, 24000);
    r.player.play(300);
    await r.ticks();
    expect(r.progress.last, ('r1', 2, true));
    await r.c.stop();
  });

  test('cutting in is silent at once; late sound and late pieces of that reply are dropped', () async {
    final r = Rig();
    await r.boot();
    await r.reply('r1', ['One.', 'Two.'], end: false);
    r.voice.sound(r.voice.jobs.first.$1, 1000);
    r.player.play(300);
    r.c.interrupt();
    expect(r.voice.cancels, 1);
    expect(r.player.flushes, greaterThan(0));
    final fed = r.player.fed.length;
    r.voice.sound(r.voice.jobs.last.$1, 1000);
    await r.reply('r1', ['Three.']);
    expect(r.player.fed, hasLength(fed));
    expect(r.voice.jobs, hasLength(2));

    await r.reply('r2', ['A new answer.']);
    r.voice.sound(r.voice.jobs.last.$1, 200);
    expect(r.player.fed, hasLength(fed + 1));
    await r.c.stop();
  });

  test('when the voice fails, what it made is played and the server speaks the rest', () async {
    final r = Rig();
    await r.boot();
    await r.reply('r1', ['One.', 'Two.', 'Three.']);
    r.voice
      ..sound(r.voice.jobs.first.$1, 1000)
      ..fail('This device is too slow for the chosen voice.');
    r.player.play(400);
    await r.ticks();
    expect(r.places, ['device'], reason: 'the first sentence is still playing');
    r.player.play(1000);
    await r.ticks();
    expect(r.progress.last, ('r1', 1, false));
    expect(r.places, ['device', 'server']);
    expect(r.c.error, contains("PAI's server is speaking instead"));
    expect(r.voice.closed, isTrue);
    r.t.serverJson({'type': 'assistant.audio.start', 'response_id': 'r1', 'sample_rate': 24000});
    final fed = r.player.fed.length;
    r.t.serverAudio(List.filled(960, 0));
    await pump();
    expect(r.player.fed, hasLength(fed + 1));
    await r.c.stop();
  });

  test('the server speaks by default, when it is too old, and when the voice is gone', () async {
    final chosen = Rig()..onDevice = false;
    await chosen.boot();
    final old = Rig();
    await old.boot(supported: false);
    final gone = Rig()..openError = const MoonshineException('The voice is no longer on this device.');
    await gone.boot();
    expect(gone.c.error, contains('is speaking instead'));
    for (final r in [chosen, old, gone]) {
      expect(r.places, isEmpty);
      expect(r.speakers, isEmpty);
      await r.c.stop();
    }
  });

  test('another voice during a call is loaded at once, going back to the server too', () async {
    final r = Rig();
    await r.boot();
    await r.c.refreshSpeaking(reopen: true);
    await r.ticks();
    expect(r.places, ['device', 'server', 'device']);
    expect(r.speakers, hasLength(2));
    expect(r.speakers.first.closed, isTrue);
    r.onDevice = false;
    await r.c.refreshSpeaking(reopen: true);
    await r.ticks();
    expect(r.places.last, 'server');
    expect(r.c.error, isNull);
    await r.c.stop();
  });

  test('a reconnect tells the new connection again and keeps the loaded voice', () async {
    final r = Rig();
    await r.boot();
    await r.reply('r1', ['One.']);
    r.t.drop();
    await pump(60);
    expect(r.voice.cancels, 1);
    await r.ready();
    expect(r.places, ['device']);
    expect(r.speakers, hasLength(1));
    await r.c.stop();
  });

  // The real library and a real voice, when they are on this computer:
  //   PAI_MOONSHINE_LIB=.../libmoonshine.so PAI_MOONSHINE_VOICES=.../tts
  final env = Platform.environment;
  final lib = env['PAI_MOONSHINE_VOICES'] == null ? null : env['PAI_MOONSHINE_LIB'];
  for (final (voice, language, text) in [
    ('piper_en_US-lessac-medium', 'en-us', 'You have three meetings tomorrow, and the first one starts at nine.'),
    ('kokoro_af_heart', 'en-us', 'You have three meetings tomorrow, and the first one starts at nine.'),
    ('kokoro_hf_alpha', 'hi-in', 'नमस्ते, आज मौसम बहुत अच्छा है।'),
  ]) {
    test('the real library speaks with $voice, also after being cut off', skip: lib == null, () async {
      final speaker = await MoonshineSpeaker.start(
        folder: env['PAI_MOONSHINE_VOICES']!,
        voice: voice,
        language: language,
        libraryPath: lib,
      );
      final sound = <int, List<int>>{};
      final first = <int, int>{};
      final done = <int, Completer<void>>{
        for (final j in [0, 2]) j: Completer<void>(),
      };
      final watch = Stopwatch()..start();
      Object? failure;
      speaker.events.listen((e) {
        switch (e) {
          case SpokenAudio():
            final pcm = e.pcm.materialize().asUint8List();
            first.putIfAbsent(e.job, () => watch.elapsedMilliseconds);
            (sound[e.job] ??= []).addAll(pcm);
            if (e.last) done[e.job]?.complete();
          case SpeakingFailed():
            failure = e.message;
        }
      });
      speaker.say(0, text);
      await done[0]!.future.timeout(const Duration(seconds: 30));
      final cut = first.length;
      speaker
        ..say(1, text)
        ..cancel()
        ..say(2, text);
      await done[2]!.future.timeout(const Duration(seconds: 30));
      expect(failure, isNull);
      expect(cut, 1);
      final ms = sound[0]!.length ~/ 48;
      // ignore: avoid_print
      print('$voice: first sound after ${first[0]} ms, $ms ms of speech, again ${sound[2]!.length ~/ 48} ms');
      expect(ms, inInclusiveRange(1200, 8000));
      expect(sound[2]!.length / sound[0]!.length, closeTo(1, 0.25), reason: 'the text after a cut is spoken whole');
      expect(pcmLevel(Uint8List.fromList(sound[0]!)), greaterThan(0.01));
      await speaker.close();
    });
  }

  test('a missing voice is an error, not a crash', skip: lib == null, () async {
    await expectLater(
      MoonshineSpeaker.start(folder: '/nowhere', voice: 'kokoro_af_heart', language: 'en-us', libraryPath: lib),
      throwsA(isA<MoonshineException>()),
    );
  });
}
