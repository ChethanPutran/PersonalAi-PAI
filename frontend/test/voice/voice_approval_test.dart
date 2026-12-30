import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/plugins/permissions/permission_models.dart';
import 'package:pai_mobile/services/voice/voice_call.dart';
import 'package:pai_mobile/services/voice/voice_controller.dart';
import 'package:pai_mobile/services/voice/voice_events.dart';
import 'package:pai_mobile/tasks/task.dart';
import 'package:pai_mobile/tasks/task_service.dart';
import 'package:pai_mobile/ui/theme/theme.dart';
import 'package:pai_mobile/ui/voice/voice_approval_prompts.dart';

import 'voice_call_test.dart' show FakeCallBackground, ready, rig;

const _confirmation = {
  'capability': 'shell.exec',
  'risk': 'high',
  'allowed_scopes': ['once'],
  'parameters_summary': [
    {'name': 'command', 'value_preview': 'df -h'},
  ],
};

VoiceServerEvent _asked(String id) => VoiceServerEvent.parse(
  '{"type":"approval.requested","task_id":"$id","capability":"shell.exec","confirmation":{"capability":"shell.exec",'
  '"risk":"high","allowed_scopes":["once"],"parameters_summary":[{"name":"command","value_preview":"df -h"}]}}',
)!;

Task _waiting(String id, {String session = 'c'}) =>
    Task.fromJson({'id': id, 'status': 'paused', 'session_id': session, 'confirmation': _confirmation});

class _Tasks implements TaskService {
  List<Task> paused = [];
  final calls = <String>[];
  Object? refuse;
  @override
  dynamic noSuchMethod(Invocation i) => super.noSuchMethod(i);
  @override
  Future<List<Task>> getTasks({String? status}) async => paused;
  @override
  Future<void> confirm(String id, ConfirmationDecision d) async {
    if (refuse != null) throw refuse!;
    calls.add('confirm:$id:${d.scope.name}');
  }

  @override
  Future<void> deny(String id) async => calls.add('deny:$id');
}

class _World {
  _World(this.tester);
  final WidgetTester tester;
  final background = FakeCallBackground()..overlay = true;
  final tasks = _Tasks();
  final navigator = GlobalKey<NavigatorState>();
  late final VoiceCall call = VoiceCall(background: background, observeLifecycle: false);
  late final VoiceApprovalPrompts prompts;
  late final VoiceController c;

  Future<void> start({AppLook look = AppLook.quiet}) async {
    await tester.pumpWidget(
      MaterialApp(
        navigatorKey: navigator,
        theme: PaiTheme.light(look: look),
        home: const Scaffold(body: Text('Notes')),
      ),
    );
    prompts = VoiceApprovalPrompts(call: call, tasks: tasks, navigator: navigator, thisDeviceId: () => 'phone');
    c = rig().$1;
    await call.begin(() => c);
    c.handleEvent(ready);
    await settle();
  }

  Future<void> settle() async {
    for (var i = 0; i < 4; i++) {
      await tester.pump(const Duration(milliseconds: 200));
    }
  }

  Future<void> away() async {
    call.didChangeAppLifecycleState(AppLifecycleState.paused);
    await settle();
  }

  Future<void> end() async {
    await tester.runAsync(() => call.end().timeout(const Duration(seconds: 2)));
    await settle();
    prompts.dispose();
  }
}

void main() {
  test('approval events keep only what the server summarized; an old server without a summary means "once"', () {
    final a = (_asked('t1') as ApprovalRequested).approval;
    expect((a.taskId, a.request.capability, a.request.risk), ('t1', 'shell.exec', ConfirmationRisk.high));
    final bare = VoiceServerEvent.parse('{"type":"approval.requested","task_id":"t2","capability":"camera.capture"}');
    expect((bare! as ApprovalRequested).approval.request.allowedScopes, [ConfirmationScope.once]);
    expect(VoiceServerEvent.parse('{"type":"approval.resolved","task_id":"t1"}'), isA<ApprovalResolved>());
  });

  for (final look in [AppLook.quiet, AppLook.hud]) {
    testWidgets('${look.name}: an approval of the call is asked above whatever screen is open', (tester) async {
      final w = _World(tester);
      await w.start(look: look);
      w.c.handleEvent(_asked('t1'));
      await w.settle();
      expect(find.textContaining('df -h'), findsWidgets);
      expect(VoiceCall.statusText(w.c), 'Waiting for your approval');
      await tester.ensureVisible(find.byKey(const Key('confirm-allow')));
      await tester.tap(find.byKey(const Key('confirm-allow')));
      await w.settle();
      expect(w.tasks.calls, ['confirm:t1:once']);
      expect(find.textContaining('df -h'), findsNothing);
      expect(w.c.approvals, isEmpty);
      expect(w.background.calls, isNot(contains('showApproval')));
      await w.end();
    });
  }

  testWidgets('answered on another device: the dialog closes and nothing is sent; the next question follows', (
    tester,
  ) async {
    final w = _World(tester);
    await w.start();
    w.c
      ..handleEvent(_asked('t1'))
      ..handleEvent(_asked('t2'));
    await w.settle();
    w.c.handleEvent(const ApprovalResolved('t1'));
    await w.settle();
    expect(find.textContaining('df -h'), findsWidgets); // t2
    w.c.handleEvent(const ApprovalResolved('t2'));
    await w.settle();
    expect(find.textContaining('df -h'), findsNothing);
    expect(find.text('Notes'), findsOneWidget);
    expect(w.tasks.calls, isEmpty);
    await w.end();
  });

  testWidgets('outside the app: a pop-up with the command; Allow once and Deny are sent, once', (tester) async {
    final w = _World(tester);
    await w.start();
    await w.away();
    w.tasks.paused = [_waiting('t1')];
    w.c.handleEvent(_asked('t1'));
    await w.settle();
    final shown = w.background.approvals.single;
    expect((shown.taskId, shown.detail, shown.risk), ('t1', 'df -h', 'High risk'));
    expect(w.prompts.popUpTaskId, 't1');
    expect(find.textContaining('df -h'), findsNothing); // not in the app at the same time
    w.background.answer!('t1', true);
    w.background.answer!('t1', true);
    await w.settle();
    expect(w.tasks.calls, ['confirm:t1:once']);
    expect(w.background.calls.last, 'hideApproval');
    w.tasks.paused = [_waiting('t2')];
    w.c.handleEvent(_asked('t2'));
    await w.settle();
    w.background.answer!('t2', false);
    await w.settle();
    expect(w.tasks.calls.last, 'deny:t2');
    await w.end();
  });

  testWidgets('outside: a stale question sends nothing, and a refused answer is asked again with the reason', (
    tester,
  ) async {
    final w = _World(tester);
    await w.start();
    await w.away();
    w.c.handleEvent(_asked('t1'));
    await w.settle();
    w.background.answer!('other', true); // not the question on screen
    await w.settle();
    expect(w.c.approvals, hasLength(1));
    w.background.answer!('t1', true); // the server no longer waits for it
    await w.settle();
    expect(w.tasks.calls, isEmpty);
    expect(w.c.approvals, isEmpty);

    w.tasks
      ..paused = [_waiting('t2')]
      ..refuse = const ConfirmationException('Not allowed here.');
    w.c.handleEvent(_asked('t2'));
    await w.settle();
    w.background.answer!('t2', true);
    await w.settle();
    expect(w.background.errors.last, 'Not allowed here.');
    expect(w.c.approvals, hasLength(1));
    await w.end();
  });

  testWidgets('coming back to the app moves the question from the pop-up into a dialog', (tester) async {
    final w = _World(tester);
    await w.start();
    await w.away();
    w.c.handleEvent(_asked('t1'));
    await w.settle();
    w.call.didChangeAppLifecycleState(AppLifecycleState.resumed);
    await w.settle();
    expect(w.background.calls, contains('hideApproval'));
    expect(w.prompts.popUpTaskId, isNull);
    expect(find.textContaining('df -h'), findsWidgets);
    await w.end();
    expect(find.textContaining('df -h'), findsNothing); // the call is over, and so is its question
  });

  testWidgets('after a reconnect the approvals that wait in this chat are looked up', (tester) async {
    final w = _World(tester);
    await w.start();
    w.tasks.paused = [_waiting('t9'), _waiting('x', session: 'another chat')];
    w.c.handleEvent(ready);
    await w.settle();
    expect(w.c.approvals.map((a) => a.taskId), ['t9']);
    await w.end();
  });
}
