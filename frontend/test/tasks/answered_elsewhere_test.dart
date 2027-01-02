// The approval dialog of Activity closes when the question is answered somewhere else (the chat, the pop-up, the web).

import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/tasks/answered_elsewhere.dart';
import 'package:pai_mobile/tasks/task.dart';
import 'package:pai_mobile/tasks/task_events.dart';
import 'package:pai_mobile/plugins/permissions/permission_models.dart';
import 'package:pai_mobile/ui/plugins/permissions/confirmation_dialog.dart';
import 'package:pai_mobile/ui/tasks/tasks_screen.dart';
import 'package:pai_mobile/ui/tasks/task_detail_screen.dart';
import 'package:pai_mobile/ui/widgets/hud/hud.dart';

import '../ui/golden_harness.dart';
import 'helpers.dart';

Task _asking(String id) => Task(
  id: id,
  title: 'Task $id',
  status: TaskStatus.paused,
  capability: 'files.read',
  createdAt: t0,
  canResume: true,
  confirmation: ConfirmationRequest.fromJson({
    'capability': 'files.read',
    'reason': 'reads a file',
  }, fallbackCapability: 'files.read'),
);

Future<void> _settle(WidgetTester t) async {
  for (var i = 0; i < 8; i++) {
    await t.pump(const Duration(milliseconds: 60));
  }
}

void main() {
  setUpAll(loadPaiFonts);
  setUp(() => HudBackground.debugFlat = true);
  tearDown(() => HudBackground.debugFlat = false);

  late FakeLiveFeed feed;
  setUp(() => feed = FakeLiveFeed());
  tearDown(() => feed.close());

  test('it completes when this task no longer asks, and for no other task', () async {
    var done = false;
    final watch = AnsweredElsewhere(live: feed, service: CountingTaskService([]), taskId: 'a');
    watch.future.then((_) => done = true);
    feed.emit(updated(_asking('a')));
    feed.emit(updated(mk('b')));
    await pumpEventQueue();
    expect(done, isFalse);
    feed.emit(updated(mk('a')));
    await pumpEventQueue();
    expect(done, isTrue);
    watch.cancel();
  });

  test('after events were lost it looks the task up', () async {
    var done = false;
    final service = CountingTaskService([mk('a')]);
    final watch = AnsweredElsewhere(live: feed, service: service, taskId: 'a');
    watch.future.then((_) => done = true);
    feed.emit(const TaskStreamResync(reason: 'gap', latestSeq: 9));
    await pumpEventQueue();
    expect((service.getCalls, done), (1, true));
    watch.cancel();
  });

  testWidgets('the dialog of the activity list closes when answered elsewhere', (t) async {
    final service = CountingTaskService([_asking('a')]);
    await pumpHud(t, TasksScreen(service: service, live: feed));
    await _settle(t);
    await t.tap(find.byTooltip('Review and approve'));
    await _settle(t);
    expect(find.byType(ConfirmationDialog), findsOneWidget);
    feed.emit(updated(mk('a'), seq: 2));
    await _settle(t);
    expect(find.byType(ConfirmationDialog), findsNothing);
    expect(service.calls, isEmpty, reason: 'nothing is answered by closing');
  });

  testWidgets('the dialog of the task page closes when answered elsewhere', (t) async {
    final service = CountingTaskService([_asking('a')]);
    await pumpHud(t, TaskDetailScreen(initialTask: _asking('a'), service: service, live: feed));
    await _settle(t);
    await t.tap(find.byTooltip('Review and approve'));
    await _settle(t);
    expect(find.byType(ConfirmationDialog), findsOneWidget);
    feed.emit(updated(mk('a'), seq: 2));
    await _settle(t);
    expect(find.byType(ConfirmationDialog), findsNothing);
  });
}
