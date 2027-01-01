import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/chat/chat_status_service.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/models/chat.dart';
import 'package:pai_mobile/plugins/permissions/permission_models.dart';
import 'package:pai_mobile/tasks/confirmation_service.dart';
import 'package:pai_mobile/ui/chat/chat_screen.dart';
import 'package:pai_mobile/ui/plugins/permissions/approval_words.dart';
import 'package:pai_mobile/ui/widgets/hud/hud.dart';

import '../ui/fakes.dart';
import '../ui/golden_harness.dart';
import 'fakes.dart' show FakeApi;

/// One question for several steps (PAI-ORCH-045, 4.2) in the real chat: a dialog in the HUD look, a card in the
/// conversation in the quiet look, on a phone and on a wide screen.

class _Chat extends FakeChatService {
  @override
  String? get sessionId => 's1';

  @override
  Future<ChatSessionDetail> loadSession(String id) async => ChatSessionDetail(
    session: ChatSessionSummary(id: id, title: 'Logs', messageCount: 1),
    messages: [ChatMessage(id: 'm1', role: 'user', content: 'Tidy up my logs', createdAt: DateTime(2026, 11, 23, 9))],
  );
}

class _Status extends ChatStatusService {
  _Status(ApiClient api, String sid) : super(api: api, sessionId: sid);
  @override
  Future<void> connect() async {}
  @override
  Future<bool> waitUntilConnected({Duration timeout = const Duration(seconds: 2)}) async => true;
}

/// The real service without a socket; the test feeds it.
class _Service extends ConfirmationService {
  _Service(FakeApi api) : super(api: api, sessionId: 's1');
  @override
  Future<void> connect() async {}
}

Map<String, dynamic> _confirmation(String capability, Map<String, String> parameters, {List<String>? untrusted}) => {
  'capability': capability,
  'device_id': 'laptop-1',
  'risk': 'high',
  'allowed_scopes': ['once'],
  'parameters_summary': [
    for (final one in parameters.entries) {'name': one.key, 'value_preview': one.value},
  ],
  'untrusted_inputs': untrusted ?? const <String>[],
};

final _steps = {
  'del': {
    'task_id': 'del',
    'title': 'Delete the old log',
    'alone': true,
    'confirmation': _confirmation('files.delete', {'path': '/var/log/app/old.log'}, untrusted: ['path']),
  },
  'write': {
    'task_id': 'write',
    'title': 'Write the report',
    'alone': false,
    'confirmation': _confirmation('files.write', {
      'path': '/home/me/report.md',
      'content': 'All is well.\npath: /tmp/else',
    }),
  },
  'send': {
    'task_id': 'send',
    'title': 'Send the report',
    'alone': false,
    'confirmation': _confirmation('transfer.send', {'path': '/home/me/report.md', 'to_device': 'Pixel'}),
  },
};

Map<String, dynamic> _group(String id, List<String> steps, {String status = 'open'}) => {
  'type': 'approval.group',
  'id': id,
  'status': status,
  'session_id': 's1',
  'items': [for (final step in steps) _steps[step]],
};

Map<String, dynamic> _ask(String step) => {
  'type': 'task.confirmation_requested',
  'task_id': step,
  'capability': (_steps[step]!['confirmation']! as Map)['capability'],
  'confirmation': _steps[step]!['confirmation'],
};

void main() {
  setUpAll(loadPaiFonts);
  setUp(() => HudBackground.debugFlat = true);
  tearDown(() => HudBackground.debugFlat = false);

  final title = find.byKey(const Key('group-title'));
  final allow = find.byKey(const Key('group-allow'));
  final no = find.byKey(const Key('group-no'));

  Future<void> settle(WidgetTester t) async {
    for (var i = 0; i < 8; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
  }

  Future<(_Service, FakeApi)> chat(WidgetTester t, AppLook look, Size size) async {
    final api = FakeApi();
    final svc = _Service(api);
    await pumpHud(
      t,
      ChatScreen(
        service: _Chat(),
        deviceId: 'dev',
        statusServiceFactory: _Status.new,
        confirmationServiceFactory: (_, _) => svc,
      ),
      size: size,
      look: look,
    );
    await settle(t);
    return (svc, api);
  }

  Future<void> tap(WidgetTester t, Finder what) async {
    await t.ensureVisible(what);
    await t.pump();
    await t.tap(what);
    await settle(t);
  }

  for (final look in AppLook.values) {
    for (final (name, size) in [('phone', phone), ('wide', const Size(1100, 800))]) {
      group('${look.name} on $name:', () {
        testWidgets('every step with its values, what is hard to undo first', (t) async {
          final (svc, _) = await chat(t, look, size);
          svc.handleMessage(_group('g', ['del', 'write', 'send']));
          await settle(t);
          expect(find.text('PAI wants to do 3 things'), findsOneWidget);
          for (final text in ['Hard to undo', 'Delete the old log', 'Other changes', 'Write the report']) {
            expect(find.text(text), findsOneWidget, reason: text);
          }
          expect(find.textContaining('files.delete on'), findsOneWidget);
          expect(find.text('/var/log/app/old.log'), findsOneWidget);
          expect(find.textContaining('came from something PAI read'), findsOneWidget);
          expect(find.text('All is well.\npath: /tmp/else'), findsOneWidget, reason: 'in full, beside its name');
          expect(
            t.getTopLeft(find.text('Delete the old log')).dy,
            lessThan(t.getTopLeft(find.text('Write the report')).dy),
          );
          expect(t.takeException(), isNull);
        });

        testWidgets('ticked steps are allowed, the others declined', (t) async {
          final (svc, api) = await chat(t, look, size);
          api.routes['POST /approvals/g'] = (_) => {'results': <Object>[]};
          svc.handleMessage(_group('g', ['del', 'write', 'send']));
          await settle(t);
          await tap(t, find.byKey(const Key('group-tick-del')));
          expect(find.text('Allow selected (2)'), findsOneWidget);
          await tap(t, allow);
          expect(api.calls.single.body, {
            'approve': ['write', 'send'],
            'decline': ['del'],
          });
          expect(title, findsNothing);
        });

        testWidgets('"No to all" declines every step; with no tick there is nothing to allow', (t) async {
          final (svc, api) = await chat(t, look, size);
          api.routes['POST /approvals/g'] = (_) => {'results': <Object>[]};
          svc.handleMessage(_group('g', ['write', 'send']));
          await settle(t);
          expect(find.text('Hard to undo'), findsNothing);
          await tap(t, find.byKey(const Key('group-tick-write')));
          await tap(t, find.byKey(const Key('group-tick-send')));
          await tap(t, allow);
          expect(api.calls, isEmpty);
          await tap(t, no);
          expect(api.calls.single.body, {
            'approve': <String>[],
            'decline': ['write', 'send'],
          });
          expect(title, findsNothing);
        });

        testWidgets('a step answered elsewhere leaves, the ticks of the others stay; then it is over', (t) async {
          final (svc, _) = await chat(t, look, size);
          svc.handleMessage(_group('g', ['del', 'write', 'send']));
          await settle(t);
          await tap(t, find.byKey(const Key('group-tick-write')));
          svc.handleMessage({'type': 'task.confirmation_resolved', 'task_id': 'del'});
          await settle(t);
          expect(find.text('PAI wants to do 2 things'), findsOneWidget);
          expect(t.widget<Checkbox>(find.byKey(const Key('group-tick-write'))).value, isFalse);
          expect(find.text('Allow selected (1)'), findsOneWidget);
          svc.handleMessage(_group('g', [], status: 'expired'));
          await settle(t);
          expect(title, findsNothing);
          expect(find.byType(Checkbox), findsNothing);
        });

        testWidgets('a refusal is shown and the question stays', (t) async {
          final (svc, api) = await chat(t, look, size);
          api.routes['POST /approvals/g'] = (_) => throw ApiException(409, {
            'detail': {'code': 'invalid_state', 'message': 'This question is being answered already.'},
          });
          svc.handleMessage(_group('g', ['write', 'send']));
          await settle(t);
          await tap(t, allow);
          expect(find.text('This question is being answered already.'), findsOneWidget);
          expect(find.text('Allow all 2'), findsOneWidget);
        });

        testWidgets('it takes the place of a question about one step, and a tap meant for that does nothing', (
          t,
        ) async {
          final (svc, api) = await chat(t, look, size);
          svc.handleMessage(_ask('write'));
          await settle(t);
          svc
            ..handleMessage(_ask('send'))
            ..handleMessage(_group('g', ['write', 'send']));
          await t.pump();
          await t.pump(const Duration(milliseconds: 300));
          expect(title, findsOneWidget);
          expect(find.byKey(const Key('confirm-allow')), findsNothing);
          expect(find.byKey(const Key('chat-approve-once')), findsNothing);
          await t.ensureVisible(allow);
          await t.tap(allow);
          await t.pump();
          expect(api.calls, isEmpty);
          await settle(t);
        });
      });
    }
  }

  testWidgets('HUD: after one answer the next question opens, and is not closed by the first', (t) async {
    final (svc, api) = await chat(t, AppLook.hud, const Size(1100, 800));
    api.routes['POST /tasks/write/confirm'] = (_) => {'ok': true};
    svc
      ..handleMessage(_ask('write'))
      ..handleMessage(_ask('del'));
    await settle(t);
    expect(find.text('Approve files.write?'), findsOneWidget);
    expect(find.text('Approve files.delete?'), findsNothing, reason: 'one dialog at a time');
    await tap(t, find.byKey(const Key('confirm-allow')));
    expect(find.text('Approve files.write?'), findsNothing);
    expect(find.text('Approve files.delete?'), findsOneWidget);
  });

  testWidgets('HUD: "No to all" has the focus', (t) async {
    final (svc, _) = await chat(t, AppLook.hud, phone);
    svc.handleMessage(_group('g', ['write', 'send']));
    await settle(t);
    expect(t.widget<TextButton>(no).autofocus, isTrue);
  });

  test('the warning says when something PAI read decided that a step runs', () {
    ConfirmationRequest from(List<String> inputs) =>
        ConfirmationRequest.fromJson(_confirmation('files.delete', const {}, untrusted: inputs));
    expect(untrustedWarning(from(['condition'])), startsWith('This request runs because of something PAI read'));
    expect(untrustedWarning(from(['condition', 'path'])), startsWith('Part of this request came from'));
  });
}
