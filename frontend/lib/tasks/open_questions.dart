import '../plugins/permissions/approval_group.dart';
import '../plugins/permissions/permission_models.dart';

/// One step that waits for the user's approval.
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

/// What waits for the user in one chat, and which question to show: one at a time, either about several steps
/// ([group]) or about one ([pending]). The one that is shown stays until it is answered, so that nothing changes under
/// the finger; only a step that became part of a group goes over to it. The web chat has the same rule
/// (`questions` in `approval-dialog.js`).
class OpenQuestions {
  final List<PendingConfirmation> _single = [];
  ApprovalGroup? _group;
  PendingConfirmation? _shown;

  PendingConfirmation? get pending => _shown;
  ApprovalGroup? get group => _shown == null ? _group : null;

  /// One step asks. A step that asks again replaces its question.
  void ask(PendingConfirmation question) {
    _single
      ..removeWhere((one) => one.taskId == question.taskId)
      ..add(question);
    _choose();
  }

  /// A group opened.
  void open(ApprovalGroup group) {
    _group = group;
    _choose();
  }

  /// The group was answered, or nobody waits any more. Steps it did not settle are asked by themselves.
  void close(String groupId) {
    if (_group?.id == groupId) _group = null;
    _choose();
  }

  /// A step has its answer, wherever it was given.
  void done(String taskId) {
    _single.removeWhere((one) => one.taskId == taskId);
    _group = _group?.without(taskId);
    _choose();
  }

  /// What the server says waits now. A question that is here already stays the same object, so it is not asked again.
  void replace(List<PendingConfirmation> waiting, ApprovalGroup? group) {
    final known = {for (final one in _single) one.taskId: one};
    _single
      ..clear()
      ..addAll([for (final one in waiting) known[one.taskId] ?? one]);
    if (!_sameSteps(_group, group)) _group = group;
    _choose();
  }

  void _choose() {
    final shown = _shown;
    if (shown != null && _single.contains(shown) && !_inGroup(shown)) return;
    _shown = _group == null ? _single.firstOrNull : null;
  }

  bool _inGroup(PendingConfirmation one) => _group?.has(one.taskId) ?? false;

  static bool _sameSteps(ApprovalGroup? a, ApprovalGroup? b) =>
      a?.id == b?.id && a?.items.length == b?.items.length && (a?.items.every((one) => b!.has(one.taskId)) ?? true);
}
