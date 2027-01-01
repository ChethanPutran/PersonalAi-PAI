// lib/tasks/confirmation_service.dart

import '../core/redact.dart';

import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

import '../core/api/api_client.dart';
import '../plugins/permissions/approval_group.dart';
import '../plugins/permissions/permission_models.dart';
import 'open_questions.dart';
import 'task_service.dart';

export 'open_questions.dart' show PendingConfirmation;

/// The WebSocket that carries `task.*` events (incl. `task.confirmation_requested`) for one chat session:
/// `WS /tasks/{session_id}/stream?ticket=<single use>` (ISS-0442; `?token=<jwt>` only from a server without tickets).
/// (`/tasks/stream` is NOT a WebSocket route — it only matches `GET /tasks/{task_id}` — so a socket opened there is
/// closed at once and no approval prompt would ever reach the user.)
@visibleForTesting
Uri confirmationSocketUri({
  required String wsBase,
  required String apiPrefix,
  required String sessionId,
  String? token,
  String? ticket,
}) => Uri.parse(
  '$wsBase$apiPrefix/tasks/${Uri.encodeComponent(sessionId)}/stream'
  '${ticket != null
      ? '?ticket=${Uri.encodeComponent(ticket)}'
      : token != null
      ? '?token=${Uri.encodeComponent(token)}'
      : ''}',
);

class ConfirmationService extends ChangeNotifier {
  final ApiClient api;
  final String sessionId;

  WebSocketChannel? _ws;
  StreamSubscription? _sub;

  final _questions = OpenQuestions();

  /// The step the user is asked about; null while [group] is asked, or nothing waits.
  PendingConfirmation? get pending => _questions.pending;

  /// Several steps that are asked about together (PAI-ORCH-045, 4.2).
  ApprovalGroup? get group => _questions.group;

  /// A step can ask twice (a connected service has its own question). The second one may arrive before the answer to
  /// the first has returned: what arrives meanwhile is kept until then, so that finishing the first does not close it.
  bool _answering = false;
  final List<dynamic> _later = [];

  /// Counts the messages and answers, so that [lookUp] can tell that its list is old.
  int _changes = 0;
  bool _disposed = false;

  ConfirmationService({required this.api, required this.sessionId});

  /// Helper to convert http/https base URL to ws/wss WebSocket URL
  String _wsBase(String baseUrl) {
    final uri = Uri.parse(baseUrl);
    final isSecure = uri.scheme == 'https';
    final scheme = isSecure ? 'wss' : 'ws';
    return uri.replace(scheme: scheme).toString();
  }

  /// The socket does not repeat what was asked while it was down (the app in the background, a lost network), and it
  /// used to stay down: the approval was then never shown in the chat. It is opened again, and [lookUp] asks what waits.
  Timer? _retry;
  int _failures = 0;
  static const _longestRetry = Duration(seconds: 30);

  /// The server refused this socket (signed out, someone else's session): trying again cannot help.
  static const _refused = {4401, 4403};

  void _lost() {
    final refused = _refused.contains(_ws?.closeCode);
    _ws = null;
    if (_disposed || refused || (_retry?.isActive ?? false)) return;
    final wait = Duration(seconds: 1 << (_failures++).clamp(0, 5));
    _retry = Timer(wait < _longestRetry ? wait : _longestRetry, () => unawaited(connect()));
  }

  /// Shows what already waits for approval in this chat and drops a question that was answered meanwhile.
  Future<void> lookUp() async {
    final before = _changes;
    try {
      final waiting = [
        for (final t in await TaskService(api).getTasks(status: 'paused'))
          if (t.awaitingConfirmation && t.sessionId == sessionId && t.confirmation!.isForDevice(api.deviceId))
            PendingConfirmation(
              taskId: t.id,
              capability: t.confirmation!.capability,
              parameters: const {},
              reason: t.confirmation!.reason ?? '',
              request: t.confirmation,
            ),
      ];
      final group = waiting.length < 2 ? null : await _openGroup();
      // Anything that arrived or was answered during the requests is newer than this list.
      if (_disposed || _answering || before != _changes) return;
      _update(() => _questions.replace(waiting, group));
    } on Object catch (e) {
      debugPrint('[ConfirmationService] Could not look up what waits for approval: $e');
    }
  }

  /// The open question about several steps of this chat. Null as well when the server cannot say (an older one has no
  /// such route): then each step is asked by itself.
  Future<ApprovalGroup?> _openGroup() async {
    try {
      final body = await api.get('/approvals');
      final groups = body is Map && body['groups'] is List ? body['groups'] as List : const [];
      return groups.map(ApprovalGroup.tryParseOpen).nonNulls.where(_isHere).firstOrNull;
    } on ApiException catch (e) {
      debugPrint('[ConfirmationService] No questions about several steps: ${e.statusCode}');
      return null;
    }
  }

  bool _isHere(ApprovalGroup group) =>
      (group.sessionId == null || group.sessionId == sessionId) && _forThisDevice(group.requestedByDevice);

  /// Asked for by ANOTHER of the user's devices (e.g. the desktop started an agent that acts on this phone): that
  /// device's user answers it, not this one.
  bool _forThisDevice(String? by) => by == null || by.isEmpty || api.deviceId == null || by == api.deviceId;

  /// Applies [change]; the listeners hear of it only when another question, or other steps, are to be shown.
  void _update(void Function() change) {
    final (pending, group) = (_questions.pending, _questions.group);
    change();
    if (_disposed) return;
    if (!identical(pending, _questions.pending) || !identical(group, _questions.group)) notifyListeners();
  }

  Future<void> connect() async {
    // Clean up any existing connection first
    await disposeConnection();

    final token = api.authToken;
    if (token == null) {
      debugPrint('[ConfirmationService] Cannot connect: auth token is null');
      return;
    }

    try {
      final base = _wsBase(api.baseUrl);
      // Remove trailing slash if present to avoid double slashes
      final cleanBase = base.endsWith('/') ? base.substring(0, base.length - 1) : base;

      final auth = await api.streamAuthQuery();
      if (_disposed) return;
      final url = confirmationSocketUri(
        wsBase: cleanBase,
        apiPrefix: api.apiPrefix,
        sessionId: sessionId,
        token: auth['token'],
        ticket: auth['ticket'],
      );

      debugPrint('[ConfirmationService] Connecting to WebSocket: ${redactUrl(url)}');
      _ws = WebSocketChannel.connect(url);

      _sub = _ws!.stream.listen(
        handleMessage,
        onError: (error) {
          debugPrint('[ConfirmationService] WebSocket error: $error');
          _lost();
        },
        onDone: () {
          debugPrint('[ConfirmationService] WebSocket connection closed.');
          _lost();
        },
      );
      unawaited(lookUp());
    } catch (e) {
      debugPrint('[ConfirmationService] Failed to connect WebSocket: $e');
      _lost();
    }
  }

  /// Parses one frame of the confirmation stream. Public so tests can feed it directly.
  @visibleForTesting
  void handleMessage(dynamic raw) {
    try {
      _failures = 0;
      final data = raw is String ? jsonDecode(raw) : raw;
      if (data is! Map) return;
      final type = data['event'] ?? data['type']; // a task's payload can have a "type" of its own
      if (type != 'task.confirmation_requested' && type != 'task.confirmation_resolved' && type != 'approval.group') {
        return;
      }
      if (_answering) {
        _later.add(raw);
        return;
      }
      _changes++;
      switch (type) {
        case 'task.confirmation_requested':
          _asked(data);
        case 'task.confirmation_resolved': // here, on another screen or device (the pop-up over other apps, the web)
          _update(() => _questions.done((data['task_id'] ?? data['id']).toString()));
        case 'approval.group':
          final group = ApprovalGroup.tryParseOpen(data);
          if (group == null) {
            _update(() => _questions.close(data['id'].toString()));
          } else if (_isHere(group)) {
            _update(() => _questions.open(group));
          }
      }
    } catch (e) {
      debugPrint('[ConfirmationService] Error parsing incoming WS message: $e');
    }
  }

  void _asked(Map<dynamic, dynamic> data) {
    final capability = data['capability'] as String? ?? 'Unknown Capability';
    final request = data['confirmation'] is Map
        ? ConfirmationRequest.fromJson(data['confirmation'], fallbackCapability: capability)
        : null;
    if (!_forThisDevice((data['requested_by_device'] ?? request?.requestedByDevice)?.toString())) return;
    final question = PendingConfirmation(
      taskId: (data['task_id'] ?? data['id']) as String,
      capability: capability,
      parameters: Map<String, dynamic>.from(data['parameters'] ?? {}),
      reason: data['reason'] as String? ?? '',
      request: request,
    );
    _update(() => _questions.ask(question));
  }

  /// Runs [send]; a refusal of the server is thrown as [ConfirmationException], so that the dialog can show it and the
  /// question stays. What arrives meanwhile is handled afterwards, once the open dialog has closed itself.
  Future<T> _answer<T>(Future<T> Function() send) async {
    _answering = true;
    try {
      return await send();
    } on ApiException catch (e) {
      debugPrint('[ConfirmationService] answer rejected: ${e.statusCode} ${e.body}');
      if (const {400, 403, 404, 409, 422}.contains(e.statusCode)) {
        throw ConfirmationException.fromBody(e.statusCode, e.body);
      }
      rethrow;
    } finally {
      _answering = false;
      _changes++;
      final later = [..._later];
      _later.clear();
      if (later.isNotEmpty) Timer.run(() => _disposed ? null : later.forEach(handleMessage));
    }
  }

  /// Approves the pending task with the user's chosen scope/binding (the shared approval
  /// dialog calls this). Unlike [confirm] it does NOT swallow server errors: a 409/422 is
  /// thrown as [ConfirmationException] so the dialog can show it and keep the task pending.
  Future<void> confirmWith(ConfirmationDecision decision) async {
    final taskId = pending?.taskId;
    if (taskId == null) {
      throw const ConfirmationException('There is nothing waiting for approval.');
    }
    await _answer(() => api.post('/tasks/$taskId/confirm', decision.toBody()));
    _update(() => _questions.done(taskId));
  }

  /// Answers the steps of [group]: those in [approve] may run, this once; those in [decline] do not. When the
  /// server did not take the answer for one of them, [lookUp] finds out whether it still waits, and for what.
  Future<void> answerGroup({required List<String> approve, required List<String> decline}) async {
    final id = group?.id;
    if (id == null) {
      throw const ConfirmationException('There is nothing waiting for approval.');
    }
    final dynamic body;
    try {
      body = await _answer(() => api.post('/approvals/$id', {'approve': approve, 'decline': decline}));
    } on ConfirmationException catch (e) {
      if (e.statusCode != 404) rethrow;
      // Answered on another screen, or its request ended, and this device did not hear of it.
      _update(() => _questions.close(id));
      unawaited(lookUp());
      return;
    }
    final results = body is Map && body['results'] is List ? body['results'] as List : const [];
    _update(() {
      for (final taskId in [...approve, ...decline]) {
        _questions.done(taskId);
      }
      _questions.close(id);
    });
    if (results.any((one) => one is Map && one['outcome'] == 'not_answered')) unawaited(lookUp());
  }

  Future<void> confirm() => _answerQuietly('confirm');

  Future<void> deny() => _answerQuietly('deny');

  Future<void> _answerQuietly(String verb) async {
    final taskId = pending?.taskId;
    if (taskId == null) return;
    try {
      await _answer(() => api.post('/tasks/$taskId/$verb', {}));
    } catch (e) {
      debugPrint('[ConfirmationService] Failed to $verb task $taskId: $e');
    } finally {
      _update(() => _questions.done(taskId));
    }
  }

  Future<void> disposeConnection() async {
    _retry?.cancel();
    await _sub?.cancel();
    _sub = null;
    await _ws?.sink.close();
    _ws = null;
  }

  @override
  void dispose() {
    _disposed = true;
    unawaited(disposeConnection());
    super.dispose();
  }
}
