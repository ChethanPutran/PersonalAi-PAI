import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/foundation.dart';

import '../../chat/chat_service.dart';
import '../../core/api/api_client.dart';
import 'audio_io.dart';
import 'device/device_listener.dart';
import 'device/device_reply.dart';
import 'device/speech_models.dart';
import 'voice_captions.dart';
import 'voice_events.dart';
import 'voice_socket.dart';
import 'voice_tuning.dart';

/// Drives a realtime voice conversation and exposes everything the UI needs.
///
/// State machine (server-authoritative, via `state` events):
///   idle ─speech.started→ listening ─transcript.final→ thinking
///        ─assistant.audio.start→ speaking ─audio.end→ idle
///   speaking/thinking ─assistant.interrupted→ idle   (queued audio is flushed)
///
/// Audio rules: binary frames are only played between `assistant.audio.start`
/// and `assistant.audio.end`/`assistant.interrupted`; frames that were already
/// in flight when an interruption happened are dropped.
class VoiceController extends ChangeNotifier {
  final VoiceSocket _socket;
  final AudioInput _mic;
  final AudioOutput _player;
  final Duration _pingEvery;

  VoiceController({
    required VoiceSocket socket,
    required AudioInput mic,
    required AudioOutput player,
    Duration pingEvery = const Duration(seconds: 20),
    this.onChatSession,
    SpeechListenerOpener? openListener,
    SpeechSpeakerOpener? openSpeaker,
  }) : _socket = socket,
       _mic = mic,
       _player = player,
       _pingEvery = pingEvery,
       _openListener = openListener,
       _openSpeaker = openSpeaker;

  /// Production wiring from the app's [ApiClient] / [ChatService].
  factory VoiceController.create({
    required ApiClient api,
    required ChatService chat,
    required String deviceId,
    String? language,
    String? voice,
    VoiceTuning tuning = const VoiceTuning(),
  }) {
    final mic = MicCapture();
    return VoiceController(
      socket: VoiceSocket(
        factory: voiceTransportFor(api),
        start: SessionStartMsg(
          sessionId: chat.sessionId,
          deviceId: deviceId,
          language: language,
          voice: voice,
          inputSampleRate: mic.sampleRate,
          vadSensitivity: tuning.sensitivity.name,
          vadPause: tuning.pause.name,
          spokenStatus: tuning.spokenStatus,
        ),
      ),
      mic: mic,
      player: createAudioOutput(),
      // Voice turns are stored in the same chat session; adopt its id so the
      // text chat shows them and keeps going from there.
      onChatSession: (id) => chat.setSessionId(id),
      openListener: openChosenListener,
      openSpeaker: openChosenSpeaker,
    )..tuning = tuning;
  }

  /// Starts listening on this device when the user chose that (null = the server listens).
  final SpeechListenerOpener? _openListener;
  SpeechListener? _listener;
  StreamSubscription<HeardEvent>? _heardSub;
  bool _serverTakesSpeech = false;
  int _heardCount = 0;

  /// The user's words are recognized on this device and no microphone audio leaves it.
  bool listeningOnDevice = false;

  /// Loads this device's voice when the user chose that (null = the server speaks).
  final SpeechSpeakerOpener? _openSpeaker;
  DeviceReply? _reply;
  bool _serverSendsText = false;

  /// Replies are spoken by this device's own voice.
  bool speakingOnDevice = false;

  /// Called with the chat session id the server attached this voice session to.
  final void Function(String chatSessionId)? onChatSession;

  /// A voice call is running in the app: the speaker belongs to it.
  static bool get live => _live.isNotEmpty;
  static final _live = <VoiceController>{};

  // ---- observable state ----------------------------------------------------
  VoiceState state = VoiceState.idle;
  VoiceConnection connection = VoiceConnection.idle;
  bool ready = false;
  bool muted = false;
  String userPartial = '';
  String userText = '';
  String assistantText = '';
  String statusMessage = '';
  String? error;
  String? chatSessionId;
  bool bargeInSupported = true;

  /// Steps of this conversation that wait for the user's tap, oldest first.
  List<VoiceApproval> get approvals => List.unmodifiable(_approvals);
  final List<VoiceApproval> _approvals = [];

  /// Raised with each connection: what was asked or answered while it was down is not repeated by the server, so
  /// whoever shows the approvals looks them up again.
  int connections = 0;

  void _ask(VoiceApproval a) {
    final at = _approvals.indexWhere((x) => x.taskId == a.taskId);
    // A step can ask twice: the newer question replaces the older one.
    at < 0 ? _approvals.add(a) : _approvals[at] = a;
  }

  /// The question was answered or is no longer open.
  void approvalAnswered(String taskId) {
    final before = _approvals.length;
    _approvals.removeWhere((a) => a.taskId == taskId);
    if (_approvals.length != before) _notify();
  }

  /// What the server says is waiting now (after a reconnect).
  void setApprovals(List<VoiceApproval> waiting) {
    _approvals
      ..clear()
      ..addAll(waiting);
    _notify();
  }

  /// Both speakers' words, live (call captions). Read [VoiceCaptions.lines].
  final VoiceCaptions captions = VoiceCaptions();

  /// 0..1, smoothed: the user's mic while listening, the assistant's voice while speaking.
  double get level => state == VoiceState.speaking ? _outLevel : _inLevel;

  /// What the user sees as "my words so far" — live partial, else the last final.
  String get userCaption => userPartial.isNotEmpty ? userPartial : userText;

  bool get active => ready && connection == VoiceConnection.connected;

  /// Started and not yet stopped (a fatal error or the server ending the session stops it on its own).
  bool get running => _started;

  // ---- internals -------------------------------------------------------------
  final List<StreamSubscription<Object?>> _subs = [];
  StreamSubscription<Uint8List>? _micSub;
  Timer? _pingTimer;
  Timer? _levelTimer;
  bool _responseOpen = false;
  bool _started = false;
  bool _disposed = false;
  double _inLevel = 0;
  double _outLevel = 0;

  // ---------------------------------------------------------------------------

  Future<void> start() async {
    if (_started || _disposed) return;
    _started = true;
    _live.add(this);
    error = null;

    if (!await _mic.ensurePermission()) {
      error = 'Microphone permission is required for voice.';
      _started = false;
      _live.remove(this);
      _notify();
      return;
    }

    _subs
      ..add(_socket.events.listen(handleEvent))
      ..add(_socket.audio.listen(handleAudio))
      ..add(
        _socket.connection.listen((c) {
          connection = c;
          if (c != VoiceConnection.connected) {
            ready = false;
            listeningOnDevice = false; // a new connection starts with the server listening and speaking
            speakingOnDevice = false;
            _reply?.cancel();
          }
          _notify();
        }),
      );

    try {
      await _socket.connect();
    } catch (e) {
      error = 'Could not start voice: $e';
      _started = false;
      _live.remove(this);
      _notify();
      return;
    }

    _pingTimer = Timer.periodic(_pingEvery, (_) => _socket.send(const PingMsg()));
    // Smooths the orb and decays levels when no frames arrive.
    _levelTimer = Timer.periodic(const Duration(milliseconds: 50), (_) {
      _inLevel *= 0.85;
      _outLevel = math.max(_player.outputLevel, _outLevel * 0.85);
      _reply?.tick();
      if (state == VoiceState.listening || state == VoiceState.speaking) _notify();
    });
  }

  /// Applies one server event. Public so tests can drive the state machine.
  @visibleForTesting
  void handleEvent(VoiceServerEvent ev) {
    switch (ev) {
      case SessionReady():
        ready = true;
        connections++;
        chatSessionId = ev.chatSessionId;
        bargeInSupported = ev.bargeIn;
        _serverTakesSpeech = ev.deviceListening;
        _serverSendsText = ev.deviceSpeaking;
        if (ev.chatSessionId.isNotEmpty) onChatSession?.call(ev.chatSessionId);
        // Set the speaker up NOW, not when the first reply arrives: opening the native audio output
        // takes 50-300 ms on a phone, and doing it at `assistant.audio.start` put that delay in front of
        // the first word of every session's first answer. (A different rate at audio.start re-opens it.)
        if (ev.outputSampleRate > 0) unawaited(_player.configure(ev.outputSampleRate));
        unawaited(_onReady(ev));
      case StateChanged():
        state = ev.state;
        if (ev.state == VoiceState.idle) {
          statusMessage = '';
          captions.dropLiveUser(); // speech that never became a request (noise, our own echo)
        }
      case SpeechStarted():
        userPartial = '';
        error = null;
        captions.dropLiveUser();
      case SpeechStopped():
        break;
      case TranscriptPartial():
        userPartial = ev.text;
        // Words picked up while PAI is talking are almost always its own voice coming back through the
        // speaker: show them only once they turn into a real barge-in (the state then leaves `speaking`).
        if (state == VoiceState.speaking) return;
        captions.userPartial(ev.turnId, ev.text);
      case TranscriptFinal():
        userText = ev.text;
        userPartial = '';
        captions.dropLiveUser(); // the same words recognized on this device
        assistantText = ''; // a new turn begins: clear the previous reply caption
        statusMessage = '';
        captions.userFinal(ev.turnId, ev.text);
      case AssistantStatus():
        statusMessage = ev.message.isNotEmpty ? ev.message : ev.stage;
      case AssistantTextDelta():
        assistantText += ev.delta;
        captions.assistantDelta(ev.responseId, ev.delta);
      case AssistantTextDone():
        assistantText = ev.text;
        captions.assistantDone(ev.responseId, ev.text);
      case AssistantAudioStart():
        _responseOpen = true;
        unawaited(_player.configure(ev.sampleRate));
      case AssistantAudioEnd():
        _responseOpen = false;
        _player.endResponse();
      case AssistantSpeak():
        _reply?.speak(ev.responseId, ev.text);
      case AssistantSpeakEnd():
        _reply?.end(ev.responseId);
      case AssistantInterrupted():
        _responseOpen = false;
        _reply?.cancel();
        unawaited(_player.flush()); // the user must hear silence immediately
        if (ev.spokenText.isNotEmpty) assistantText = ev.spokenText;
        captions.assistantInterrupted(ev.responseId, ev.spokenText);
        _outLevel = 0;
      case VoiceError():
        error = ev.message;
        if (ev.fatal) unawaited(stop());
      case SessionEnded():
        ready = false;
        unawaited(stop());
      case ApprovalRequested():
        _ask(ev.approval);
      case ApprovalResolved():
        _approvals.removeWhere((a) => a.taskId == ev.taskId);
      case Pong():
      case UnknownVoiceEvent():
        break;
    }
    _notify();
  }

  /// Applies one binary audio frame from the server.
  @visibleForTesting
  void handleAudio(Uint8List pcm) {
    if (!_responseOpen) return; // late frame of an interrupted/finished response
    _player.feed(pcm);
  }

  Future<void> _onReady(SessionReady ev) async {
    unawaited(refreshListening());
    unawaited(refreshSpeaking());
    if (_micSub != null || muted || _disposed) return; // already streaming (reconnect) or muted
    await _startMic();
  }

  // ---- listening on this device --------------------------------------------------

  /// Applies the user's choice of where to listen: at the start of a call, after a reconnect and when it is changed
  /// during one. The server listens until this device is ready, and again when it cannot go on.
  Future<void> refreshListening({bool reopen = false}) async {
    if (reopen) await _closeListener();
    if (!active || _disposed) return;
    if (_listener == null && _serverTakesSpeech) {
      try {
        final opened = await _openListener?.call(tuning.pause);
        if (opened != null && (_disposed || !_started || _listener != null)) {
          await opened.close(); // the call ended, or another start won, while the model was loading
        } else if (opened != null) {
          _listener = opened;
          _heardSub = opened.events.listen(_onHeard);
        }
      } catch (e) {
        debugPrint('[Voice] listening on the device failed: $e');
        error = "$e PAI's server is listening instead.";
      }
    }
    if (_disposed) return;
    final onDevice = _listener != null && active && _serverTakesSpeech;
    if (onDevice != listeningOnDevice) {
      listeningOnDevice = onDevice;
      _socket.send(SessionUpdateMsg(listening: onDevice ? SpeechPlace.device : SpeechPlace.server));
    }
    _notify();
  }

  Future<void> _closeListener() async {
    final listener = _listener;
    _listener = null;
    await _heardSub?.cancel();
    _heardSub = null;
    captions.dropLiveUser();
    await listener?.close();
  }

  void _onHeard(HeardEvent ev) {
    switch (ev) {
      case HeardPartial():
        if (!active) return;
        final talking = state == VoiceState.speaking || state == VoiceState.thinking;
        if (talking) {
          // PAI's own voice from the speaker is not the user cutting in.
          if (!bargeInSupported || _wordsOf(ev.text).length < 2 || _repeatsAssistant(ev.text)) return;
          interrupt();
        }
        if (state == VoiceState.idle) state = VoiceState.listening;
        userPartial = ev.text;
        captions.userPartial('device-$_heardCount', ev.text);
      case HeardFinal():
        _heardCount++;
        userPartial = '';
        if (active && !_repeatsAssistant(ev.text)) {
          _socket.send(InputSpeechMsg(ev.text, speechMs: ev.speechMs, finalizeMs: ev.finalizeMs));
        } else {
          captions.dropLiveUser();
          if (state == VoiceState.listening) state = VoiceState.idle;
        }
      case ListeningFailed():
        error = "${ev.message} PAI's server is listening instead.";
        unawaited(
          _closeListener().then((_) {
            if (!active) return;
            listeningOnDevice = false;
            _socket.send(const SessionUpdateMsg(listening: SpeechPlace.server));
            _notify();
          }),
        );
    }
    _notify();
  }

  static List<String> _wordsOf(String text) =>
      RegExp(r"[\p{L}\p{N}']+", unicode: true).allMatches(text.toLowerCase()).map((m) => m[0]!).toList();

  /// While PAI talks: are these (mostly) its own words? The server checks finished requests again.
  bool _repeatsAssistant(String text) {
    if (state != VoiceState.speaking) return false;
    final said = _wordsOf(assistantText).toSet();
    final heard = _wordsOf(text);
    return heard.isNotEmpty && heard.where(said.contains).length >= heard.length * 0.6;
  }

  // ---- speaking on this device ---------------------------------------------------

  /// Applies the user's choice of where PAI's voice is made, like [refreshListening]. A reply that is being spoken
  /// is finished where it was begun, or handed to the server.
  Future<void> refreshSpeaking({bool reopen = false}) async {
    final current = _reply;
    if (reopen && current != null) {
      if (speakingOnDevice) {
        current.handOver(''); // comes back here through [_speakerDone] once what was made has been played
        return;
      }
      _reply = null;
      await current.close();
    }
    if (!active || _disposed) return;
    if (_reply == null && _serverSendsText) {
      try {
        final opened = await _openSpeaker?.call();
        if (opened != null && (_disposed || !_started || _reply != null)) {
          await opened.close(); // the call ended, or another start won, while the voice was loading
        } else if (opened != null) {
          _reply = DeviceReply(opened, _player, onProgress: _onReplyProgress, onFailed: _speakerDone);
        }
      } catch (e) {
        debugPrint('[Voice] speaking on the device failed: $e');
        error = "$e PAI's server is speaking instead.";
      }
    }
    if (_disposed) return;
    final onDevice = _reply != null && active && _serverSendsText;
    if (onDevice != speakingOnDevice) {
      speakingOnDevice = onDevice;
      _socket.send(SessionUpdateMsg(speaking: onDevice ? SpeechPlace.device : SpeechPlace.server));
    }
    _notify();
  }

  void _onReplyProgress(String responseId, int begun, {required bool done}) {
    // Known here before the server says so: what the microphone hears from now on may be PAI itself.
    if (!done && begun > 0 && state == VoiceState.thinking) state = VoiceState.speaking;
    _socket.send(OutputProgressMsg(responseId, begun, done: done));
  }

  /// This device's voice stopped: it failed ([why]), or the user changed the choice (empty). The server speaks on.
  void _speakerDone(String why) {
    final old = _reply;
    _reply = null;
    unawaited(old?.close());
    if (active && speakingOnDevice) _socket.send(const SessionUpdateMsg(speaking: SpeechPlace.server));
    speakingOnDevice = false;
    if (why.isEmpty) {
      unawaited(refreshSpeaking());
    } else {
      error = "$why PAI's server is speaking instead.";
    }
    _notify();
  }

  Future<void> _startMic() async {
    try {
      final frames = await _mic.start();
      _micSub = frames.listen(
        (f) {
          _inLevel = math.max(_inLevel * 0.5, math.min(1.0, pcmLevel(f) * 6));
          if (!active || muted) return;
          listeningOnDevice ? _listener?.add(f) : _socket.sendAudio(f);
        },
        onError: (Object e) {
          error = 'Microphone error: $e';
          _notify();
        },
      );
    } catch (e) {
      error = 'Could not open the microphone: $e';
      _notify();
    }
  }

  // ---- user actions ------------------------------------------------------------

  /// Mute really stops the recorder (the OS mic indicator goes off), it does not
  /// just stop sending.
  Future<void> setMuted(bool value) async {
    if (muted == value) return;
    muted = value;
    _notify();
    if (value) {
      await _micSub?.cancel();
      _micSub = null;
      await _mic.stop();
      _inLevel = 0;
      if (listeningOnDevice) _listener?.flush();
    } else if (ready) {
      await _startMic();
    }
    _notify();
  }

  Future<void> toggleMute() => setMuted(!muted);

  /// The user's microphone sensitivity / pause length. Applied to the live call at once and kept for reconnects.
  VoiceTuning tuning = const VoiceTuning();

  void setTuning(VoiceTuning t) {
    if (t == tuning) return;
    tuning = t;
    _listener?.setPause(t.pause);
    _socket.setTuning(sensitivity: t.sensitivity.name, pause: t.pause.name, spokenStatus: t.spokenStatus);
    _socket.send(
      SessionUpdateMsg(vadSensitivity: t.sensitivity.name, vadPause: t.pause.name, spokenStatus: t.spokenStatus),
    );
    _notify();
  }

  /// The user picked another voice of the server; the next answer uses it. (It is saved on the account, so a new
  /// connection has it anyway.)
  void useServerVoice(String voice) => _socket.send(SessionUpdateMsg(voice: voice));

  /// Stop the assistant talking right now (the orb / stop button).
  void interrupt() {
    _responseOpen = false;
    _reply?.cancel();
    unawaited(_player.flush()); // local, instant — don't wait for the server round trip
    _socket.send(const ResponseCancelMsg());
  }

  /// Type a message inside the voice session; it is answered with voice too.
  void sendText(String text) {
    final t = text.trim();
    if (t.isEmpty) return;
    userText = t;
    userPartial = '';
    assistantText = '';
    captions.userTyped(t);
    _socket.send(InputTextMsg(t));
    _notify();
  }

  Future<void> stop() async {
    if (!_started) return;
    _started = false;
    _pingTimer?.cancel();
    _levelTimer?.cancel();
    await _micSub?.cancel();
    _micSub = null;
    await _mic.stop();
    await _closeListener();
    listeningOnDevice = false;
    final reply = _reply;
    _reply = null;
    speakingOnDevice = false;
    await reply?.close();
    for (final s in _subs) {
      await s.cancel();
    }
    _subs.clear();
    await _socket.close();
    await _player.flush();
    _live.remove(this);
    ready = false;
    state = VoiceState.idle;
    _approvals.clear(); // still answerable from the chat and Activity
    _notify();
  }

  void _notify() {
    if (!_disposed) notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    unawaited(
      stop().then((_) async {
        await _mic.dispose();
        await _player.dispose();
      }),
    );
    super.dispose();
  }
}
