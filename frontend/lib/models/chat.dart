import '../integrations/integration.dart';

class ChatResponse {
  final String message;
  final String status;
  final String sessionId;
  final List<Map<String, dynamic>> tasks;

  /// Services the request named that the user could connect (none from an older server).
  final List<ConnectOffer> connect;

  /// How long the server took to answer, in milliseconds (null from an older server).
  final int? elapsedMs;

  ChatResponse({
    required this.message,
    required this.status,
    required this.sessionId,
    required this.tasks,
    this.connect = const [],
    this.elapsedMs,
  });

  factory ChatResponse.fromJson(Map<String, dynamic> j) => ChatResponse(
    message: j['message']?.toString() ?? '',
    status: j['status']?.toString() ?? 'unknown',
    sessionId: j['session_id']?.toString() ?? '',
    tasks: ((j['tasks'] as List?) ?? []).cast<Map<String, dynamic>>(),
    connect: [
      if (j['connect'] case final List<Object?> rows)
        for (final r in rows) ?ConnectOffer.tryParse(r),
    ],
    elapsedMs: (j['elapsed_ms'] as num?)?.toInt(),
  );
}

class ChatSessionSummary {
  final String id;
  final String title;
  final int messageCount;
  final DateTime? lastMessageAt;

  /// The newest message as one plain line (the sessions list only), or null.
  final String? preview;
  ChatSessionSummary({
    required this.id,
    required this.title,
    required this.messageCount,
    this.lastMessageAt,
    this.preview,
  });

  factory ChatSessionSummary.fromJson(Map<String, dynamic> j) => ChatSessionSummary(
    id: j['id'] as String,
    title: j['title'] as String? ?? 'New chat',
    messageCount: (j['message_count'] as num?)?.toInt() ?? 0,
    lastMessageAt: j['last_message_at'] != null ? DateTime.parse(j['last_message_at'] as String) : null,
    preview: (j['preview'] as String?)?.trim().isEmpty ?? true ? null : (j['preview'] as String).trim(),
  );
}

class ChatMessage {
  final String id;
  final String role; // 'user' | 'assistant'
  final String content;
  final DateTime createdAt;

  /// Names of the files attached to a user message (the server keeps only names, never the text).
  final List<String> attachments;

  /// Size in bytes of an attached file, by name, when known (messages stored before the server kept it have none).
  final Map<String, int> attachmentSizes;
  ChatMessage({
    required this.id,
    required this.role,
    required this.content,
    required this.createdAt,
    this.attachments = const [],
    this.attachmentSizes = const {},
  });
  factory ChatMessage.fromJson(Map<String, dynamic> j) => ChatMessage(
    id: j['id'] as String,
    role: j['role'] as String,
    content: j['content'] as String,
    createdAt: DateTime.parse(j['created_at'] as String),
    attachments: j['attachments'] is List
        ? [
            for (final a in j['attachments'] as List)
              if (a is Map && a['name'] != null) a['name'].toString(),
          ]
        : const [],
    attachmentSizes: j['attachments'] is List
        ? {
            for (final a in j['attachments'] as List)
              if (a is Map && a['name'] != null && a['size'] is num) a['name'].toString(): (a['size'] as num).toInt(),
          }
        : const {},
  );
}

class ChatSessionDetail {
  final ChatSessionSummary session;
  final List<ChatMessage> messages;

  /// How much of the chat is summarized (null from a server that predates it).
  final ChatContextState? context;
  ChatSessionDetail({required this.session, required this.messages, this.context});
  factory ChatSessionDetail.fromJson(Map<String, dynamic> j) => ChatSessionDetail(
    session: ChatSessionSummary.fromJson(j['session']),
    messages: (j['messages'] as List).map((e) => ChatMessage.fromJson(e)).toList(),
    context: j['context'] is Map ? ChatContextState.fromJson(Map<String, dynamic>.from(j['context'] as Map)) : null,
  );
}

/// Where a fold of older messages into the session summary is (PAI-MEM-008 "UI status").
enum CompactionPhase {
  started,
  folded,
  rejected,
  failed,
  skipped;

  static CompactionPhase? fromWire(Object? v) {
    for (final p in values) {
      if (p.name == v) return p;
    }
    return null;
  }
}

/// One step of a fold, pushed over the chat status stream (`chat.compaction`). Counts only, never the summary text.
class ChatCompaction {
  final String sessionId;
  final CompactionPhase phase;
  final int foldedMessages;
  final int summarizedMessages;

  const ChatCompaction({
    required this.sessionId,
    required this.phase,
    this.foldedMessages = 0,
    this.summarizedMessages = 0,
  });

  static ChatCompaction? fromJson(Object? raw) {
    if (raw is! Map) return null;
    final phase = CompactionPhase.fromWire(raw['phase']);
    final sid = raw['session_id'];
    if (phase == null || sid is! String) return null;
    return ChatCompaction(
      sessionId: sid,
      phase: phase,
      foldedMessages: (raw['folded_messages'] as num?)?.toInt() ?? 0,
      summarizedMessages: (raw['summarized_messages'] as num?)?.toInt() ?? 0,
    );
  }
}

/// The session detail's `context`: what the model reads word for word and how much as a summary.
class ChatContextState {
  final bool enabled;
  final int historyWindow;
  final int summarizedMessages;
  final DateTime? summaryUpdatedAt;
  final bool compacting;
  final CompactionPhase? lastPhase;

  const ChatContextState({
    this.enabled = false,
    this.historyWindow = 10,
    this.summarizedMessages = 0,
    this.summaryUpdatedAt,
    this.compacting = false,
    this.lastPhase,
  });

  factory ChatContextState.fromJson(Map<String, dynamic> j) => ChatContextState(
    enabled: j['enabled'] == true,
    historyWindow: (j['history_window'] as num?)?.toInt() ?? 10,
    summarizedMessages: (j['summarized_messages'] as num?)?.toInt() ?? 0,
    summaryUpdatedAt: j['summary_updated_at'] is String ? DateTime.tryParse(j['summary_updated_at'] as String) : null,
    compacting: j['compacting'] == true,
    lastPhase: CompactionPhase.fromWire(j['last_phase']),
  );
}

class ChatStatus {
  final String sessionId;
  final String requestId;
  final String stage; // planning | planned | executing | replying | done | failed
  final String message;
  final double? progress;
  final Map<String, dynamic> details;
  final DateTime timestamp;

  const ChatStatus({
    required this.sessionId,
    required this.requestId,
    required this.stage,
    required this.message,
    required this.timestamp,
    this.progress,
    this.details = const {},
  });

  factory ChatStatus.fromJson(Map<String, dynamic> j) {
    return ChatStatus(
      sessionId: j['session_id']?.toString() ?? '',
      requestId: j['request_id']?.toString() ?? '',
      stage: j['stage']?.toString() ?? '',
      message: j['message']?.toString() ?? '',
      progress: (j['progress'] as num?)?.toDouble(),
      details: j['details'] is Map ? Map<String, dynamic>.from(j['details'] as Map) : const {},
      timestamp: DateTime.tryParse(j['timestamp']?.toString() ?? '')?.toLocal() ?? DateTime.now(),
    );
  }

  bool get isTerminal => stage == 'done' || stage == 'failed' || stage == 'completed' || stage == 'superseded';
  bool get isFailure => stage == 'failed';
}
