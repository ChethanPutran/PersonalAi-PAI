// lib/agents/agent_service.dart
//
// Client for the backend's long-running agents (`/agents`, see src/pai/agent/README.md): list them and
// pause / resume / cancel. Parsing is tolerant: an unknown state is treated as "not active".
import 'package:flutter/foundation.dart';

import '../core/api/api_client.dart';

enum AgentRunState {
  pending,
  running,
  waitingUser,
  paused,
  completed,
  failed,
  cancelled,
  unknown;

  static AgentRunState fromWire(Object? v) => switch (v?.toString()) {
        'pending' => pending,
        'running' => running,
        'waiting_user' => waitingUser,
        'paused' => paused,
        'completed' => completed,
        'failed' => failed,
        'cancelled' => cancelled,
        _ => unknown,
      };

  /// Still working or waiting: something the user may want to continue or stop.
  bool get isActive => this == pending || this == running || this == waitingUser || this == paused;
}

@immutable
class AgentRunInfo {
  const AgentRunInfo({
    required this.id,
    required this.name,
    required this.goal,
    required this.state,
    this.steps = 0,
    this.pendingQuestion,
    this.pauseReason,
    this.deviceId,
    this.error,
    this.result,
    this.tools = const [],
    this.lastSeq = 0,
  });

  final String id;
  final String name;
  final String goal;
  final AgentRunState state;
  final int steps;
  final String? pendingQuestion;

  /// "device_offline" when the server paused it because the device went away (the app was closed).
  final String? pauseReason;
  final String? deviceId;
  final String? error;
  final String? result;
  final List<String> tools;
  final int lastSeq;

  bool get pausedByDeviceLoss => state == AgentRunState.paused && pauseReason == 'device_offline';

  factory AgentRunInfo.fromJson(Map<String, dynamic> j) => AgentRunInfo(
        id: (j['id'] ?? '').toString(),
        name: (j['name'] ?? j['goal'] ?? 'Agent').toString(),
        goal: (j['goal'] ?? '').toString(),
        state: AgentRunState.fromWire(j['state']),
        steps: (j['steps'] is int) ? j['steps'] as int : 0,
        pendingQuestion: j['pending_question']?.toString(),
        pauseReason: j['pause_reason']?.toString(),
        deviceId: j['device_id']?.toString(),
        error: j['error']?.toString(),
        result: j['result']?.toString(),
        tools: [for (final t in (j['tools'] is List ? j['tools'] as List : const [])) t.toString()],
        lastSeq: (j['last_seq'] is int) ? j['last_seq'] as int : 0,
      );
}

/// One line of an agent's log (what it thought, did, saw, said or asked).
@immutable
class AgentLogEvent {
  const AgentLogEvent({required this.seq, required this.kind, required this.data});
  final int seq;
  final String kind; // thought | action | observation | message | question | user | final | error | state
  final Map<String, dynamic> data;

  factory AgentLogEvent.fromJson(Map<String, dynamic> j) => AgentLogEvent(
        seq: (j['seq'] is int) ? j['seq'] as int : 0,
        kind: (j['kind'] ?? '').toString(),
        data: {for (final e in j.entries) if (e.key != 'seq' && e.key != 'kind' && e.key != 'ts') e.key: e.value},
      );

  /// A short human line for the feed, or null for events not worth showing.
  String? get summary {
    switch (kind) {
      case 'thought':
        return data['text']?.toString();
      case 'action':
        final args = data['args'];
        return '${data['tool']}${args is Map && args.isNotEmpty ? '  $args' : ''}';
      case 'observation':
        return (data['ok'] == false ? 'failed: ' : '') + (data['preview']?.toString() ?? '');
      case 'message':
        return data['text']?.toString();
      case 'question':
        return data['question']?.toString();
      case 'user':
        return data['text']?.toString();
      case 'final':
        return data['result']?.toString();
      case 'error':
        return data['error']?.toString();
      case 'state':
        return 'state: ${data['state']}';
    }
    return null;
  }
}

@immutable
class AgentToolInfo {
  const AgentToolInfo(this.id, this.description);
  final String id;
  final String description;

  /// The plugin / family this tool belongs to (`files` for `files.read`).
  String get family => id.contains('.') ? id.substring(0, id.indexOf('.')) : id;
}

class AgentService {
  AgentService({required this.api});
  final ApiClient api;

  /// The user's agents, newest first. Unparsable entries are skipped, never thrown.
  Future<List<AgentRunInfo>> list() async {
    final raw = await api.get('/agents');
    final items = raw is List ? raw : (raw is Map && raw['agents'] is List ? raw['agents'] as List : const []);
    final out = <AgentRunInfo>[];
    for (final i in items) {
      if (i is Map) {
        try {
          out.add(AgentRunInfo.fromJson(Map<String, dynamic>.from(i)));
        } catch (e) {
          debugPrint('[AgentService] skipping unparsable agent: $e');
        }
      }
    }
    return out;
  }

  Future<AgentRunInfo> get(String id) async =>
      AgentRunInfo.fromJson(Map<String, dynamic>.from(await api.get('/agents/$id') as Map));

  /// Starts an agent. An empty [tools] list lets the server choose the tools that fit the goal.
  Future<AgentRunInfo> start({required String goal, List<String> tools = const [], String? deviceId}) async {
    final raw = await api.post('/agents', {
      'goal': goal,
      'tools': tools.isEmpty ? ['auto'] : tools,
      'device_id': ?deviceId,
    });
    return AgentRunInfo.fromJson(Map<String, dynamic>.from(raw as Map));
  }

  /// Everything an agent could be given (for the picker).
  Future<List<AgentToolInfo>> availableTools() async {
    final raw = await api.get('/agents/tools');
    final items = raw is Map && raw['tools'] is List ? raw['tools'] as List : const [];
    return [
      for (final t in items)
        if (t is Map) AgentToolInfo(t['id'].toString(), (t['description'] ?? '').toString())
    ];
  }

  /// What "choose for me" would give this goal.
  Future<List<String>> suggestTools(String goal) async {
    final raw = await api.post('/agents/suggest-tools', {'goal': goal});
    return [for (final t in (raw is Map && raw['tools'] is List ? raw['tools'] as List : const [])) t.toString()];
  }

  /// Events after [after] (poll with the returned `lastSeq`).
  Future<({List<AgentLogEvent> events, int lastSeq})> log(String id, {int after = 0}) async {
    final raw = await api.get('/agents/$id/log', query: {'after': '$after'});
    final map = raw is Map ? raw : const {};
    final events = [
      for (final e in (map['events'] is List ? map['events'] as List : const []))
        if (e is Map) AgentLogEvent.fromJson(Map<String, dynamic>.from(e))
    ];
    return (events: events, lastSeq: (map['last_seq'] is int) ? map['last_seq'] as int : after);
  }

  Future<void> message(String id, String text) async => api.post('/agents/$id/messages', {'text': text});

  Future<void> pause(String id) async => api.post('/agents/$id/pause', {});
  Future<void> resume(String id) async => api.post('/agents/$id/resume', {});
  Future<void> cancel(String id) async => api.post('/agents/$id/cancel', {});
}
