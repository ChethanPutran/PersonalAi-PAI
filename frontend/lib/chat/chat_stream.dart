import 'dart:convert';

import '../models/chat.dart';
import '../skills/skill_checklist.dart';
import 'sse_client.dart';

/// Typed events of `POST /chat/stream`:
///   event `status` {stage,message,elapsed_ms} · `plan` {steps,stage} · `step` {task_id,capability,state,error,title,
///   device_id,device_name,duration_ms,elapsed_ms} · `confirm` {task_id,...} · `confirm_done` {task_id,outcome} ·
///   `skill.run` {name,steps} · `skill.step` {step,title,status,note} · `skill.waiting` {question,can_change} · `delta` {delta} · `done` {…ChatResponse, elapsed_ms = the total} · `error` {message}
sealed class ChatStreamEvent {
  const ChatStreamEvent();

  /// Returns `null` for events this client doesn't know (forward compatible) or
  /// whose payload is not valid JSON.
  static ChatStreamEvent? fromSse(SseEvent e) {
    final Object? json;
    try {
      json = e.data.isEmpty ? const <String, Object?>{} : jsonDecode(e.data);
    } on FormatException {
      return null;
    }
    if (e.event == SseClient.silenceEvent) return ChatStreamSilence(json == true);
    if (json is! Map<String, dynamic>) return null;
    switch (e.event) {
      case 'status':
        return ChatStreamStatus(
          stage: json['stage']?.toString() ?? '',
          message: json['message']?.toString() ?? '',
          elapsedMs: (json['elapsed_ms'] as num?)?.toInt(),
        );
      case 'plan':
        final steps = json['steps'];
        return ChatStreamPlan(
          steps: [
            if (steps is List)
              for (final s in steps)
                if (s is Map<String, dynamic> && (s['task_id']?.toString() ?? '').isNotEmpty) ChatPlanStep.fromJson(s),
          ],
          stage: (json['stage'] as num?)?.toInt(),
        );
      case 'step':
        return ChatStreamStep(
          taskId: json['task_id']?.toString() ?? '',
          capability: json['capability']?.toString() ?? '',
          state: json['state']?.toString() ?? '',
          error: json['error']?.toString(),
          title: _text(json['title']),
          deviceId: _text(json['device_id']),
          deviceName: _text(json['device_name']),
          durationMs: (json['duration_ms'] as num?)?.toInt(),
          elapsedMs: (json['elapsed_ms'] as num?)?.toInt(),
          summary: _text(json['summary']),
        );
      case 'confirm':
        return ChatStreamConfirm(taskId: json['task_id']?.toString() ?? '', done: false);
      case 'confirm_done':
        return ChatStreamConfirm(taskId: json['task_id']?.toString() ?? '', done: true);
      case 'skill.run':
        final steps = json['steps'];
        return ChatStreamSkillRun(
          SkillChecklist(
            name: json['name']?.toString() ?? '',
            steps: [
              if (steps is List)
                for (final s in steps) ?SkillChecklistStep.tryParse(s),
            ],
          ),
        );
      case 'skill.step':
        final step = SkillChecklistStep.tryParse(json);
        return step == null ? null : ChatStreamSkillStep(step);
      case 'skill.waiting':
        final question = _text(json['question']);
        return question == null
            ? null
            : ChatStreamSkillWaiting(SkillCheckpoint(question: question, canChange: json['can_change'] == true));
      case 'delta':
        return ChatStreamDelta(json['delta']?.toString() ?? '');
      case 'done':
        return ChatStreamDone(ChatResponse.fromJson(json));
      case 'error':
        return ChatStreamError(json['message']?.toString() ?? 'Unknown error');
      default:
        return null;
    }
  }
}

/// A non-empty string, or null.
String? _text(Object? v) {
  final s = v?.toString().trim() ?? '';
  return s.isEmpty ? null : s;
}

/// One step of a plan, before it runs (`plan` event).
class ChatPlanStep {
  const ChatPlanStep({
    required this.taskId,
    this.capability = '',
    this.title,
    this.deviceId,
    this.deviceName,
    this.dependsOn = const [],
  });

  factory ChatPlanStep.fromJson(Map<String, dynamic> json) => ChatPlanStep(
    taskId: json['task_id'].toString(),
    capability: json['capability']?.toString() ?? '',
    title: _text(json['title']),
    deviceId: _text(json['device_id']),
    deviceName: _text(json['device_name']),
    dependsOn: [
      if (json['depends_on'] is List)
        for (final d in json['depends_on'] as List) d.toString(),
    ],
  );

  final String taskId;
  final String capability;

  /// The step in words ("Read disk-policy.md"), or null when the server sent none.
  final String? title;

  /// The device the plan names, or null when PAI picks it while running.
  final String? deviceId;
  final String? deviceName;
  final List<String> dependsOn;
}

/// The steps a plan (a first plan, a later stage, a replacement) is about to run, before any of them starts. The
/// frames of one request are merged by task id.
class ChatStreamPlan extends ChatStreamEvent {
  const ChatStreamPlan({required this.steps, this.stage});
  final List<ChatPlanStep> steps;
  final int? stage;
}

/// A step of this request waits for the user's approval ([done] false), or that wait ended ([done] true).
class ChatStreamConfirm extends ChatStreamEvent {
  const ChatStreamConfirm({required this.taskId, required this.done});
  final String taskId;
  final bool done;
}

/// The request runs a skill: its steps, before the first one starts.
class ChatStreamSkillRun extends ChatStreamEvent {
  const ChatStreamSkillRun(this.checklist);
  final SkillChecklist checklist;
}

/// One step of the running skill changed.
class ChatStreamSkillStep extends ChatStreamEvent {
  const ChatStreamSkillStep(this.step);
  final SkillChecklistStep step;
}

/// The running skill stopped at a checkpoint: the request ends, and the user says how to go on.
class ChatStreamSkillWaiting extends ChatStreamEvent {
  const ChatStreamSkillWaiting(this.checkpoint);
  final SkillCheckpoint checkpoint;
}

class ChatStreamStatus extends ChatStreamEvent {
  final String stage;
  final String message;

  /// Milliseconds since the server received the request (null from an older server). A stage line lasts until the
  /// next frame.
  final int? elapsedMs;
  const ChatStreamStatus({required this.stage, required this.message, this.elapsedMs});
}

/// A plan task started or finished (`step` event): [state] is running | completed | failed | ...
class ChatStreamStep extends ChatStreamEvent {
  final String taskId;
  final String capability;
  final String state;
  final String? error;

  /// The step in words, the device (planned while running, the one that ran it when finished) and, on finish, how
  /// long it ran on the server. Null when the server sent none (older servers).
  final String? title;
  final String? deviceId;
  final String? deviceName;
  final int? durationMs;

  /// Milliseconds since the server received the request (null from an older server).
  final int? elapsedMs;

  /// What a finished step produced, in a few words ("12 entries", "wrote 2.1 KB"): built by the server from the
  /// output's shape, never its text. Null while running, on failure, or from an older server.
  final String? summary;
  const ChatStreamStep({
    required this.taskId,
    required this.capability,
    required this.state,
    this.error,
    this.title,
    this.deviceId,
    this.deviceName,
    this.durationMs,
    this.elapsedMs,
    this.summary,
  });
}

/// Made by the app, not the server: nothing has arrived for a while ([silent]), or the server is heard again.
class ChatStreamSilence extends ChatStreamEvent {
  const ChatStreamSilence(this.silent);
  final bool silent;
}

class ChatStreamDelta extends ChatStreamEvent {
  final String delta;
  const ChatStreamDelta(this.delta);
}

class ChatStreamDone extends ChatStreamEvent {
  final ChatResponse response;
  const ChatStreamDone(this.response);
}

class ChatStreamError extends ChatStreamEvent {
  final String message;
  const ChatStreamError(this.message);
}
