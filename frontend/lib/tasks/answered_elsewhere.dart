// lib/tasks/answered_elsewhere.dart

import 'dart:async';

import 'package:flutter/foundation.dart';

import 'task_event_stream.dart';
import 'task_events.dart';
import 'task_service.dart';

/// Watches one task while its approval dialog is open, so that the dialog closes when the question is answered
/// somewhere else: in the chat, in the pop-up over other apps, on the web or on another device.
class AnsweredElsewhere {
  AnsweredElsewhere({required TaskLiveFeed? live, required TaskService service, required String taskId}) {
    _events = live?.events.listen(
      (event) {
        switch (event) {
          case TaskUpdated(:final task):
            if (task.id == taskId && !task.awaitingConfirmation) _answered();
          case TaskStreamResync(): // what happened meanwhile is not sent again
            unawaited(_lookUp(service, taskId));
          case TaskStreamReady():
            break;
        }
      },
      onError: (Object e) => debugPrint('[AnsweredElsewhere] live feed error: $e'),
    );
  }

  final _done = Completer<void>();
  StreamSubscription<TaskStreamEvent>? _events;

  /// Completes when the task no longer waits for an answer.
  Future<void> get future => _done.future;

  void _answered() {
    if (!_done.isCompleted) _done.complete();
  }

  Future<void> _lookUp(TaskService service, String taskId) async {
    try {
      final task = await service.getTask(taskId);
      if (!task.awaitingConfirmation) _answered();
    } on Object catch (e) {
      debugPrint('[AnsweredElsewhere] could not look up task $taskId: $e');
    }
  }

  /// Stops watching; call it when the dialog has closed.
  void cancel() => unawaited(_events?.cancel());
}
