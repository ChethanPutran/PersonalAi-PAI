import 'dart:convert';

import '../../plugins/permissions/permission_models.dart';

/// Typed mirror of the backend voice wire protocol
/// (`src/pai/voice/models.py`). Binary frames are raw PCM16LE mono and are
/// handled by [VoiceSocket]; everything here is the JSON text frames.

enum VoiceState { idle, listening, thinking, speaking }

VoiceState _stateFrom(String? s) => switch (s) {
  'listening' => VoiceState.listening,
  'thinking' => VoiceState.thinking,
  'speaking' => VoiceState.speaking,
  _ => VoiceState.idle,
};

/// Where speech becomes text, or text becomes speech (the names are the wire values).
enum SpeechPlace { server, device }

enum InterruptReason { bargeIn, cancel, newInput, unknown }

InterruptReason _reasonFrom(String? s) => switch (s) {
  'barge_in' => InterruptReason.bargeIn,
  'cancel' => InterruptReason.cancel,
  'new_input' => InterruptReason.newInput,
  _ => InterruptReason.unknown,
};

// ---------------------------------------------------------------------------
// server -> client
// ---------------------------------------------------------------------------

sealed class VoiceServerEvent {
  const VoiceServerEvent();

  /// Parses one JSON text frame. Returns `null` for malformed JSON (the
  /// caller logs and ignores it); unknown `type`s become [UnknownVoiceEvent]
  /// so a newer server never breaks an older client.
  static VoiceServerEvent? parse(String raw) {
    final Object? decoded;
    try {
      decoded = jsonDecode(raw);
    } on FormatException {
      return null;
    }
    if (decoded is! Map<String, dynamic>) return null;
    final j = decoded;
    final type = j['type'];
    if (type is! String) return null;

    String s(String k) => j[k]?.toString() ?? '';
    String? sn(String k) => j[k]?.toString();

    switch (type) {
      case 'session.ready':
        final limits = (j['limits'] as Map?) ?? const {};
        final caps = (j['capabilities'] as Map?) ?? const {};
        return SessionReady(
          voiceSessionId: s('voice_session_id'),
          chatSessionId: s('chat_session_id'),
          inputSampleRate: (j['input_sample_rate'] as num?)?.toInt() ?? 16000,
          outputSampleRate: (j['output_sample_rate'] as num?)?.toInt() ?? 24000,
          maxUtteranceSeconds: (limits['max_utterance_seconds'] as num?)?.toDouble() ?? 30,
          idleTimeoutSeconds: (limits['idle_timeout_seconds'] as num?)?.toDouble() ?? 120,
          maxSessionSeconds: (limits['max_session_seconds'] as num?)?.toDouble() ?? 3600,
          stt: caps['stt']?.toString() ?? '',
          tts: caps['tts']?.toString() ?? '',
          partialTranscripts: caps['partial_transcripts'] == true,
          bargeIn: caps['barge_in'] == true,
          deviceListening: caps['device_listening'] == true,
          deviceSpeaking: caps['device_speaking'] == true,
        );
      case 'state':
        return StateChanged(_stateFrom(sn('state')), turnId: sn('turn_id'));
      case 'speech.started':
        return SpeechStarted(s('turn_id'));
      case 'speech.stopped':
        return SpeechStopped(s('turn_id'));
      case 'transcript.partial':
        return TranscriptPartial(s('turn_id'), s('text'));
      case 'transcript.final':
        return TranscriptFinal(s('turn_id'), s('text'));
      case 'assistant.status':
        return AssistantStatus(s('turn_id'), s('stage'), s('message'));
      case 'assistant.text.delta':
        return AssistantTextDelta(s('turn_id'), s('response_id'), s('delta'));
      case 'assistant.text.done':
        return AssistantTextDone(s('turn_id'), s('response_id'), s('text'));
      case 'assistant.audio.start':
        return AssistantAudioStart(s('response_id'), (j['sample_rate'] as num?)?.toInt() ?? 24000);
      case 'assistant.audio.end':
        return AssistantAudioEnd(s('response_id'));
      case 'assistant.speak':
        return AssistantSpeak(s('response_id'), s('text'));
      case 'assistant.speak.end':
        return AssistantSpeakEnd(s('response_id'));
      case 'assistant.interrupted':
        return AssistantInterrupted(
          responseId: sn('response_id'),
          reason: _reasonFrom(sn('reason')),
          spokenText: s('spoken_text'),
        );
      case 'error':
        return VoiceError(code: s('code'), message: s('message'), fatal: j['fatal'] == true);
      case 'pong':
        return Pong(sn('id'));
      case 'approval.requested':
        return ApprovalRequested(
          VoiceApproval(
            taskId: s('task_id'),
            // Without the server's summary (an older one) the strictest reading: this one time only.
            request: ConfirmationRequest.fromJson(j['confirmation'], fallbackCapability: s('capability')),
          ),
        );
      case 'approval.resolved':
        return ApprovalResolved(s('task_id'));
      case 'session.ended':
        return SessionEnded(s('reason'));
      default:
        return UnknownVoiceEvent(type);
    }
  }
}

class SessionReady extends VoiceServerEvent {
  final String voiceSessionId;
  final String chatSessionId;
  final int inputSampleRate;
  final int outputSampleRate;
  final double maxUtteranceSeconds;
  final double idleTimeoutSeconds;
  final double maxSessionSeconds;
  final String stt;
  final String tts;
  final bool partialTranscripts;
  final bool bargeIn;

  /// The server takes sentences recognized on this device ([InputSpeechMsg]); an older one does not.
  final bool deviceListening;

  /// The server can send the reply as text for this device to speak ([AssistantSpeak]).
  final bool deviceSpeaking;
  const SessionReady({
    required this.voiceSessionId,
    required this.chatSessionId,
    required this.inputSampleRate,
    required this.outputSampleRate,
    required this.maxUtteranceSeconds,
    required this.idleTimeoutSeconds,
    required this.maxSessionSeconds,
    required this.stt,
    required this.tts,
    required this.partialTranscripts,
    required this.bargeIn,
    this.deviceListening = false,
    this.deviceSpeaking = false,
  });
}

class StateChanged extends VoiceServerEvent {
  final VoiceState state;
  final String? turnId;
  const StateChanged(this.state, {this.turnId});
}

class SpeechStarted extends VoiceServerEvent {
  final String turnId;
  const SpeechStarted(this.turnId);
}

class SpeechStopped extends VoiceServerEvent {
  final String turnId;
  const SpeechStopped(this.turnId);
}

class TranscriptPartial extends VoiceServerEvent {
  final String turnId;
  final String text;
  const TranscriptPartial(this.turnId, this.text);
}

class TranscriptFinal extends VoiceServerEvent {
  final String turnId;
  final String text;
  const TranscriptFinal(this.turnId, this.text);
}

class AssistantStatus extends VoiceServerEvent {
  final String turnId;
  final String stage;
  final String message;
  const AssistantStatus(this.turnId, this.stage, this.message);
}

class AssistantTextDelta extends VoiceServerEvent {
  final String turnId;
  final String responseId;
  final String delta;
  const AssistantTextDelta(this.turnId, this.responseId, this.delta);
}

class AssistantTextDone extends VoiceServerEvent {
  final String turnId;
  final String responseId;
  final String text;
  const AssistantTextDone(this.turnId, this.responseId, this.text);
}

class AssistantAudioStart extends VoiceServerEvent {
  final String responseId;
  final int sampleRate;
  const AssistantAudioStart(this.responseId, this.sampleRate);
}

class AssistantAudioEnd extends VoiceServerEvent {
  final String responseId;
  const AssistantAudioEnd(this.responseId);
}

/// A piece of the reply for this device to speak; pieces come in order.
class AssistantSpeak extends VoiceServerEvent {
  final String responseId;
  final String text;
  const AssistantSpeak(this.responseId, this.text);
}

/// The reply has no more pieces.
class AssistantSpeakEnd extends VoiceServerEvent {
  final String responseId;
  const AssistantSpeakEnd(this.responseId);
}

class AssistantInterrupted extends VoiceServerEvent {
  final String? responseId;
  final InterruptReason reason;
  final String spokenText;
  const AssistantInterrupted({this.responseId, required this.reason, this.spokenText = ''});
}

class VoiceError extends VoiceServerEvent {
  final String code;
  final String message;
  final bool fatal;
  const VoiceError({required this.code, required this.message, this.fatal = false});
}

class Pong extends VoiceServerEvent {
  final String? id;
  const Pong(this.id);
}

class SessionEnded extends VoiceServerEvent {
  final String reason;
  const SessionEnded(this.reason);
}

/// A step of this conversation that waits for the user. Answered by a tap only: nothing said can approve it.
class VoiceApproval {
  final String taskId;

  /// What the server says about it (masked values, the scopes it allows).
  final ConfirmationRequest request;
  const VoiceApproval({required this.taskId, required this.request});
}

class ApprovalRequested extends VoiceServerEvent {
  final VoiceApproval approval;
  const ApprovalRequested(this.approval);
}

/// Answered, here or on another device: the question can go.
class ApprovalResolved extends VoiceServerEvent {
  final String taskId;
  const ApprovalResolved(this.taskId);
}

class UnknownVoiceEvent extends VoiceServerEvent {
  final String type;
  const UnknownVoiceEvent(this.type);
}

// ---------------------------------------------------------------------------
// client -> server
// ---------------------------------------------------------------------------

sealed class VoiceClientMessage {
  const VoiceClientMessage();
  Map<String, Object?> toJson();
  String encode() => jsonEncode(toJson());
}

class SessionStartMsg extends VoiceClientMessage {
  final String? sessionId;
  final String? deviceId;
  final String? language;
  final String? voice;
  final int? inputSampleRate;
  final String? vadSensitivity; // low | normal | high
  final String? vadPause; // quick | normal | relaxed
  final bool? spokenStatus; // say tool steps aloud; null = the server's default
  final String clientName;
  final String clientVersion;
  const SessionStartMsg({
    this.sessionId,
    this.deviceId,
    this.language,
    this.voice,
    this.inputSampleRate,
    this.vadSensitivity,
    this.vadPause,
    this.spokenStatus,
    this.clientName = 'pai_mobile',
    this.clientVersion = '1.0.0',
  });

  SessionStartMsg copyWith({String? sessionId, String? vadSensitivity, String? vadPause, bool? spokenStatus}) =>
      SessionStartMsg(
        sessionId: sessionId ?? this.sessionId,
        deviceId: deviceId,
        language: language,
        voice: voice,
        inputSampleRate: inputSampleRate,
        vadSensitivity: vadSensitivity ?? this.vadSensitivity,
        vadPause: vadPause ?? this.vadPause,
        spokenStatus: spokenStatus ?? this.spokenStatus,
        clientName: clientName,
        clientVersion: clientVersion,
      );

  @override
  Map<String, Object?> toJson() => {
    'type': 'session.start',
    if (sessionId != null) 'session_id': sessionId,
    if (deviceId != null) 'device_id': deviceId,
    if (language != null) 'language': language,
    if (voice != null) 'voice': voice,
    if (inputSampleRate != null) 'input_sample_rate': inputSampleRate,
    if (vadSensitivity != null) 'vad_sensitivity': vadSensitivity,
    if (vadPause != null) 'vad_pause': vadPause,
    if (spokenStatus != null) 'spoken_status': spokenStatus,
    'client': {'name': clientName, 'version': clientVersion},
  };
}

class SessionUpdateMsg extends VoiceClientMessage {
  final String? language;
  final String? voice;
  final String? vadSensitivity;
  final String? vadPause;
  final bool? spokenStatus;

  /// `device`: speech arrives as [InputSpeechMsg] and no microphone audio is sent; `server`: the other way round.
  final SpeechPlace? listening;

  /// `device`: replies arrive as [AssistantSpeak] instead of audio.
  final SpeechPlace? speaking;
  const SessionUpdateMsg({
    this.language,
    this.voice,
    this.vadSensitivity,
    this.vadPause,
    this.spokenStatus,
    this.listening,
    this.speaking,
  });
  @override
  Map<String, Object?> toJson() => {
    'type': 'session.update',
    if (language != null) 'language': language,
    if (voice != null) 'voice': voice,
    if (vadSensitivity != null) 'vad_sensitivity': vadSensitivity,
    if (vadPause != null) 'vad_pause': vadPause,
    if (spokenStatus != null) 'spoken_status': spokenStatus,
    if (listening != null) 'listening': listening!.name,
    if (speaking != null) 'speaking': speaking!.name,
  };
}

/// A request the user SAID, recognized on this device. The server treats it like its own transcript.
class InputSpeechMsg extends VoiceClientMessage {
  final String text;
  final int speechMs;
  final int finalizeMs;
  const InputSpeechMsg(this.text, {this.speechMs = 0, this.finalizeMs = 0});
  @override
  Map<String, Object?> toJson() => {
    'type': 'input.speech',
    'text': text,
    'speech_ms': speechMs,
    'finalize_ms': finalizeMs,
  };
}

/// How much of a reply this device has spoken: [begun] pieces started to play, or all of them did ([done]).
class OutputProgressMsg extends VoiceClientMessage {
  final String responseId;
  final int begun;
  final bool done;
  const OutputProgressMsg(this.responseId, this.begun, {this.done = false});
  @override
  Map<String, Object?> toJson() => {'type': 'output.progress', 'response_id': responseId, 'begun': begun, 'done': done};
}

class InputTextMsg extends VoiceClientMessage {
  final String text;
  const InputTextMsg(this.text);
  @override
  Map<String, Object?> toJson() => {'type': 'input.text', 'text': text};
}

class ResponseCancelMsg extends VoiceClientMessage {
  const ResponseCancelMsg();
  @override
  Map<String, Object?> toJson() => {'type': 'response.cancel'};
}

class PingMsg extends VoiceClientMessage {
  final String? id;
  const PingMsg([this.id]);
  @override
  Map<String, Object?> toJson() => {'type': 'ping', if (id != null) 'id': id};
}

class SessionEndMsg extends VoiceClientMessage {
  const SessionEndMsg();
  @override
  Map<String, Object?> toJson() => {'type': 'session.end'};
}
