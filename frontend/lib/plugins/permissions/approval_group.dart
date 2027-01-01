import 'package:flutter/foundation.dart';

import 'permission_models.dart';

/// One step of an [ApprovalGroup].
@immutable
class ApprovalItem {
  const ApprovalItem({required this.taskId, required this.title, required this.request, this.alone = false});

  final String taskId;

  /// What the step does, in the words of the plan; what really runs is in [request].
  final String title;
  final ConfirmationRequest request;

  /// Hard to undo, or it reaches other people: shown before the rest, under its own heading.
  final bool alone;

  static ApprovalItem? _tryParse(Object? json) {
    if (json is! Map || json['task_id'] == null) return null;
    final request = ConfirmationRequest.fromJson(json['confirmation']);
    return ApprovalItem(
      taskId: json['task_id'].toString(),
      title: (json['title'] ?? request.capability).toString(),
      request: request,
      alone: json['alone'] != false,
    );
  }
}

/// Several steps of one request that wait for the user at the same time (PAI-ORCH-045, 4.2): one question, one answer
/// per step, each for this run only.
@immutable
class ApprovalGroup {
  const ApprovalGroup({required this.id, required this.items, this.sessionId, this.requestedByDevice});

  final String id;
  final List<ApprovalItem> items;
  final String? sessionId;

  /// The device the request came from, or null. Only that device asks.
  final String? requestedByDevice;

  /// The group in an `approval.group` event or in `GET /approvals`; null when it is not open.
  static ApprovalGroup? tryParseOpen(Object? json) {
    if (json is! Map || json['id'] == null || json['status'] != 'open' || json['items'] is! List) return null;
    final by = json['requested_by_device']?.toString();
    final items = [
      for (final raw in json['items'] as List)
        if (ApprovalItem._tryParse(raw) case final ApprovalItem item) item,
    ];
    if (items.isEmpty) return null;
    return ApprovalGroup(
      id: json['id'].toString(),
      items: items,
      sessionId: json['session_id']?.toString(),
      requestedByDevice: by == null || by.isEmpty ? null : by,
    );
  }

  /// The same question with [change] made to what each step asks (the names of devices).
  ApprovalGroup withRequests(ConfirmationRequest Function(ConfirmationRequest) change) => ApprovalGroup(
    id: id,
    items: [
      for (final one in items)
        ApprovalItem(taskId: one.taskId, title: one.title, request: change(one.request), alone: one.alone),
    ],
    sessionId: sessionId,
    requestedByDevice: requestedByDevice,
  );

  bool has(String taskId) => items.any((item) => item.taskId == taskId);

  /// The same question without a step that has its answer; null when none is left.
  ApprovalGroup? without(String taskId) {
    final left = [
      for (final item in items)
        if (item.taskId != taskId) item,
    ];
    if (left.isEmpty) return null;
    return ApprovalGroup(id: id, items: left, sessionId: sessionId, requestedByDevice: requestedByDevice);
  }
}
