class ChatResponse {
  final String message;
  final String status;
  final String sessionId;
  final List<Map<String, dynamic>> tasks;

  ChatResponse({required this.message, required this.status, required this.sessionId, required this.tasks});

  factory ChatResponse.fromJson(Map<String, dynamic> j) => ChatResponse(
    message: j['message']?.toString() ?? '',
    status: j['status']?.toString() ?? 'unknown',
    sessionId: j['session_id']?.toString() ?? '',
    tasks: ((j['tasks'] as List?) ?? []).cast<Map<String, dynamic>>(),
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
  ChatSessionDetail({required this.session, required this.messages});
  factory ChatSessionDetail.fromJson(Map<String, dynamic> j) => ChatSessionDetail(
    session: ChatSessionSummary.fromJson(j['session']),
    messages: (j['messages'] as List).map((e) => ChatMessage.fromJson(e)).toList(),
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
