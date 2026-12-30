import 'dart:async';

import 'package:flutter/widgets.dart';

import '../../core/api/api_client.dart';
import '../../plugins/permissions/permission_models.dart';
import '../../services/voice/voice_call.dart';
import '../../services/voice/voice_controller.dart';
import '../../services/voice/voice_events.dart';
import '../../tasks/task_service.dart';
import '../plugins/permissions/approval_words.dart';
import '../plugins/permissions/confirmation_dialog.dart';

/// Asks for the approvals of a running voice call wherever the user is (PAI-FE-012): the approval dialog above any
/// screen of the app, and a pop-up (or a notification) over other apps while PAI is not in front.
///
/// The answer is always a tap; it goes through the tasks API like every other approval, where the server checks it
/// again. The pop-up outside the app offers only "Allow once" and "Deny": anything wider is chosen in the app.
class VoiceApprovalPrompts {
  VoiceApprovalPrompts({required this.call, required this.tasks, required this.navigator, required this.thisDeviceId}) {
    call.addListener(_update);
    call.background.onApproval = (id, allow) => unawaited(answerOutside(id, allow: allow));
  }

  final VoiceCall call;
  final TaskService tasks;
  final GlobalKey<NavigatorState> navigator;
  final String? Function() thisDeviceId;

  /// The dialog on screen: its question and what closes it when the question is answered elsewhere.
  VoiceApproval? _shown;
  Completer<void>? _closeShown;

  bool _dialogOpen = false; // a dialog that is still sending its answer stays a moment after its question is gone

  VoiceApproval? _outside;
  bool _popUp = false;
  bool _answering = false;
  VoiceController? _controller;
  int _connections = 0;
  bool _disposed = false;

  /// The task the pop-up over other apps is asking about (the accessibility panel then leaves it alone).
  String? get popUpTaskId => _popUp ? _outside?.taskId : null;

  void _update() {
    if (_disposed) return;
    final c = call.controller;
    if (!identical(c, _controller)) {
      _controller = c;
      _connections = c?.connections ?? 0;
    } else if (c != null && c.connections != _connections) {
      _connections = c.connections;
      if (_connections > 1) unawaited(_lookUp(c));
    }
    final waiting = c?.approvals ?? const <VoiceApproval>[];
    final next = waiting.isEmpty ? null : waiting.first;

    if (_shown != null && !waiting.any((a) => identical(a, _shown))) _closeDialog();
    if (next == null || !call.inBackground) {
      if (_outside != null) {
        _outside = null;
        _popUp = false;
        unawaited(call.background.hideApproval());
      }
      if (next != null && !_dialogOpen) _showDialog(next);
    } else if (!identical(next, _outside)) {
      _outside = next;
      unawaited(_showOutside(next));
    }
  }

  /// The connection was lost and is back: the server does not repeat what it asked meanwhile.
  Future<void> _lookUp(VoiceController c) async {
    try {
      final waiting = await tasks.getTasks(status: 'paused');
      if (_disposed || !identical(c, call.controller)) return;
      final known = {for (final a in c.approvals) a.taskId: a};
      c.setApprovals([
        for (final t in waiting)
          if (t.awaitingConfirmation && t.sessionId == c.chatSessionId && t.confirmation!.isForDevice(thisDeviceId()))
            known[t.id] ?? VoiceApproval(taskId: t.id, request: t.confirmation!),
      ]);
    } on Object catch (e) {
      debugPrint('[VoiceApprovalPrompts] could not look up what waits for approval: $e');
    }
  }

  // ---- in the app -------------------------------------------------------------

  void _showDialog(VoiceApproval a) {
    final context = navigator.currentContext;
    if (context == null || !context.mounted) return;
    final controller = _controller;
    final close = Completer<void>();
    _shown = a;
    _closeShown = close;
    _dialogOpen = true;
    unawaited(
      showConfirmationDialog(
        context,
        request: a.request,
        onConfirm: (decision) => tasks.confirm(a.taskId, decision),
        onDeny: () => _deny(a.taskId),
        answeredElsewhere: close.future,
      ).whenComplete(() {
        _dialogOpen = false;
        if (identical(_shown, a)) {
          _shown = null;
          _closeShown = null;
        }
        // Answered by the dialog, or gone: either way this question is over.
        if (!close.isCompleted) controller?.approvalAnswered(a.taskId);
        _update();
      }),
    );
  }

  Future<void> _deny(String taskId) async {
    try {
      await tasks.deny(taskId);
    } on ApiException catch (e) {
      if (e.statusCode != 404 && e.statusCode != 409) rethrow; // nothing waits any more: that is what "Deny" wants
    }
  }

  void _closeDialog() {
    final close = _closeShown;
    _shown = null;
    _closeShown = null;
    if (close != null && !close.isCompleted) close.complete();
  }

  // ---- over other apps ----------------------------------------------------------

  Future<void> _showOutside(VoiceApproval a, {String? error}) async {
    final shown = await call.background.showApproval(describe(a), error: error);
    if (identical(_outside, a)) _popUp = shown;
  }

  /// A tap on the pop-up. Acts only on the question it shows, and only while the server still waits for it.
  @visibleForTesting
  Future<void> answerOutside(String taskId, {required bool allow}) async {
    final a = _outside;
    if (a == null || a.taskId != taskId || _answering) return;
    _answering = true;
    try {
      final waiting = await tasks.getTasks(status: 'paused');
      if (waiting.any((t) => t.id == taskId && t.awaitingConfirmation)) {
        allow ? await tasks.confirm(taskId, const ConfirmationDecision.once()) : await _deny(taskId);
      }
      _controller?.approvalAnswered(taskId);
    } on ConfirmationException catch (e) {
      if (identical(_outside, a)) await _showOutside(a, error: e.message);
    } on Object catch (e) {
      debugPrint('[VoiceApprovalPrompts] sending the answer failed: $e');
      if (identical(_outside, a)) await _showOutside(a, error: 'Could not send your answer. Try again.');
    } finally {
      _answering = false;
    }
  }

  /// The words of the pop-up: everything the dialog in the app would show about what is being approved.
  @visibleForTesting
  static OutsideApproval describe(VoiceApproval a) {
    final r = a.request;
    final detail =
        approvalSubject(r) ?? [for (final p in r.parametersSummary) '${p.name}: ${p.valuePreview}'].join('\n');
    return OutsideApproval(
      taskId: a.taskId,
      title: approvalQuestion(r),
      detail: detail,
      risk: riskLabel(r.risk),
      warning: r.untrustedInputs.isEmpty ? '' : untrustedWarning(r),
    );
  }

  void dispose() {
    _disposed = true;
    call.removeListener(_update);
    call.background.onApproval = null;
    _closeDialog();
    if (_outside != null) unawaited(call.background.hideApproval());
  }
}
