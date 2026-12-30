// lib/tasks/confirmation_service.dart

import '../core/redact.dart';

import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

import '../core/api/api_client.dart';
import '../plugins/permissions/permission_models.dart';
import 'task_service.dart';

class PendingConfirmation {
  final String taskId;
  final String capability;
  final Map<String, dynamic> parameters;
  final String reason;

  /// What the approval dialog shows: risk, parameter summary and — from the server — which
  /// scopes (once / session / always) and parameter bindings may be offered. Built from the
  /// event's `confirmation` block; older events without one get a "once only" request.
  final ConfirmationRequest request;

  PendingConfirmation({
    required this.taskId,
    required this.capability,
    required this.parameters,
    required this.reason,
    ConfirmationRequest? request,
  }) : request = request ?? ConfirmationRequest.legacy(capability: capability, parameters: parameters, reason: reason);
}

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

  PendingConfirmation? _pending;
  PendingConfirmation? get pending => _pending;

  /// A step can ask twice (a connected service has its own question). The second one may arrive before the answer to
  /// the first has returned: it is kept until then, so that finishing the first does not close it.
  bool _answering = false;
  dynamic _nextQuestion;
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
    final before = _pending;
    try {
      final waiting = [
        for (final t in await TaskService(api).getTasks(status: 'paused'))
          if (t.awaitingConfirmation && t.sessionId == sessionId && t.confirmation!.isForDevice(api.deviceId)) t,
      ];
      // Anything that arrived or was answered during the request is newer than this list.
      if (_disposed || _answering || !identical(before, _pending)) return;
      if (before != null && waiting.any((t) => t.id == before.taskId)) return;
      if (before == null && waiting.isEmpty) return;
      final next = waiting.firstOrNull;
      _pending = next == null
          ? null
          : PendingConfirmation(
              taskId: next.id,
              capability: next.confirmation!.capability,
              parameters: const {},
              reason: next.confirmation!.reason ?? '',
              request: next.confirmation,
            );
      notifyListeners();
    } on Object catch (e) {
      debugPrint('[ConfirmationService] Could not look up what waits for approval: $e');
    }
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
      if (data is Map && (data['type'] ?? data['event']) == 'task.confirmation_resolved') {
        // Answered on another screen or device (the pop-up over other apps, the web).
        if (!_answering && _pending != null && _pending!.taskId == (data['task_id'] ?? data['id'])) {
          _pending = null;
          notifyListeners();
        }
        return;
      }
      if (data is Map &&
          (data['type'] == 'task.confirmation_requested' || data['event'] == 'task.confirmation_requested')) {
        final capability = data['capability'] as String? ?? 'Unknown Capability';
        final parameters = Map<String, dynamic>.from(data['parameters'] ?? {});
        final reason = data['reason'] as String? ?? '';
        final request = data['confirmation'] is Map
            ? ConfirmationRequest.fromJson(data['confirmation'], fallbackCapability: capability)
            : null;
        // Asked for by ANOTHER of the user's devices (e.g. the desktop started an agent that acts on this
        // phone): that device's user answers it, not this one.
        final by = (data['requested_by_device'] ?? request?.requestedByDevice)?.toString();
        if (by != null && by.isNotEmpty && api.deviceId != null && by != api.deviceId) return;
        if (_answering) {
          _nextQuestion = raw;
          return;
        }
        _pending = PendingConfirmation(
          taskId: (data['task_id'] ?? data['id']) as String,
          capability: capability,
          parameters: parameters,
          reason: reason,
          request: request,
        );
        notifyListeners();
      }
    } catch (e) {
      debugPrint('[ConfirmationService] Error parsing incoming WS message: $e');
    }
  }

  /// Approves the pending task with the user's chosen scope/binding (the shared approval
  /// dialog calls this). Unlike [confirm] it does NOT swallow server errors: a 409/422 is
  /// thrown as [ConfirmationException] so the dialog can show it and keep the task pending.
  Future<void> confirmWith(ConfirmationDecision decision) async {
    final taskId = _pending?.taskId;
    if (taskId == null) {
      throw const ConfirmationException('There is nothing waiting for approval.');
    }
    _answering = true;
    try {
      await api.post('/tasks/$taskId/confirm', decision.toBody());
    } on ApiException catch (e) {
      debugPrint('[ConfirmationService] confirm($taskId) rejected: ${e.statusCode} ${e.body}');
      if (e.statusCode == 409 || e.statusCode == 422 || e.statusCode == 400 || e.statusCode == 403) {
        throw ConfirmationException.fromBody(e.statusCode, e.body);
      }
      rethrow;
    } finally {
      _answering = false;
      final next = _nextQuestion;
      _nextQuestion = null;
      // After the open dialog closed itself.
      if (next != null) Timer.run(() => _disposed ? null : handleMessage(next));
    }
    _pending = null;
    notifyListeners();
  }

  Future<void> confirm() async {
    if (_pending == null) return;
    final taskId = _pending!.taskId;
    try {
      await api.post('/tasks/$taskId/confirm', {});
    } catch (e) {
      debugPrint('[ConfirmationService] Failed to confirm task $taskId: $e');
    } finally {
      _pending = null;
      notifyListeners();
    }
  }

  Future<void> deny() async {
    if (_pending == null) return;
    final taskId = _pending!.taskId;
    try {
      await api.post('/tasks/$taskId/deny', {});
    } catch (e) {
      debugPrint('[ConfirmationService] Failed to deny task $taskId: $e');
    } finally {
      _pending = null;
      notifyListeners();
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
