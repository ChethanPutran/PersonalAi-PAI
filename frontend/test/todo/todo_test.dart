// The To-do screen (PAI-BIP-012): reading items, the groups, adding, ticking with an undo, the editor, the lists, a change
// made in chat, and the switch. Every screen test runs in both looks.
import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/todo/todo.dart';
import 'package:pai_mobile/todo/todo_api.dart';
import 'package:pai_mobile/ui/todo/todo_screen.dart';

import '../ui/golden_harness.dart';
import 'fake_todo.dart';

/// Lets a dialog or snack bar settle (the HUD backdrop animates forever, so no pumpAndSettle).
Future<void> settle(WidgetTester t) async {
  for (var i = 0; i < 4; i++) {
    await t.pump(const Duration(milliseconds: 250));
  }
}

Future<void> tapKey(WidgetTester t, String key) async {
  await t.ensureVisible(find.byKey(Key(key)));
  await t.pump();
  await t.tap(find.byKey(Key(key)));
  await settle(t);
}

void main() {
  setUpAll(loadPaiFonts);

  test('a due date is shown with the digits the server sent, whatever this device thinks the time zone is', () {
    final now = DateTime(2026, 12, 24, 10);
    String? label(String raw) => TodoDue.tryParse(raw)?.label(now);
    expect(label('2026-12-24T17:00+05:30'), 'Today 17:00');
    expect([label('2026-12-25'), label('2026-12-23')], ['Tomorrow', 'Yesterday']);
    expect([label('2026-12-31'), label('2027-01-03')], ['31 Dec', '3 Jan 2027']);
    expect(label('soon'), isNull);
    expect(TodoDue.tryParse('2026-12-24T17:00+05:30')!.wire, '2026-12-24T17:00');
  });

  test('rows are read tolerantly and put in their group', () {
    final now = DateTime(2026, 12, 24, 10);
    TodoBucket bucket(Map<String, Object?> more) => Todo.tryParse({'id': '1', 'title': 'x', ...more})!.bucket(now);
    expect(bucket({'due': '2026-12-24T09:00+05:30', 'overdue': true}), TodoBucket.overdue);
    expect(bucket({'due': '2026-12-24'}), TodoBucket.today);
    expect(bucket({'due': '2026-12-25'}), TodoBucket.later);
    expect(bucket({'due': 7}), TodoBucket.undated);
    expect(Todo.tryParse({'title': 'no id'}), isNull);
  });

  test('the API client says what it changes, and tells "off" and "refused" from other errors', () async {
    final seen = <String>[];
    Future<void> against(int status, String answer, Future<void> Function(TodoApi) body) => http.runWithClient(
      () => body(HttpTodoApi(ApiClient(baseUrl: 'http://pai'))),
      () => MockClient((r) async {
        seen.add('${r.method} ${r.url.path.split('/todos').last}?${r.url.query} ${r.body}');
        return http.Response(answer, status, headers: {'content-type': 'application/json'});
      }),
    );
    await against(200, '{"items":[{"id":"1","title":"Milk"},{"id":2}],"lists":["Shopping"]}', (api) async {
      final page = await api.list(list: 'Shopping');
      expect([page.items.single.title, ...page.lists], ['Milk', 'Shopping']);
      await api.setDone('a/b', done: true);
      await api.save('1', TodoDraft(title: ' Milk ', due: TodoDue(DateTime(2026, 12, 24)), remind: true));
    });
    expect(seen, [
      'GET ?done=false&list=Shopping ',
      'PATCH /a%2Fb? {"done":true}',
      'PATCH /1? {"title":"Milk","note":"","due":"2026-12-24","remind":true}',
    ]);
    await against(403, '{"detail":{"code":"todo_plugin_disabled","message":"Off."}}', (api) async {
      await expectLater(api.list(), throwsA(isA<TodoOffException>()));
    });
    await against(422, '{"detail":"That time has already passed."}', (api) async {
      await expectLater(api.delete('1'), throwsA(isA<TodoRefusedException>()));
    });
    await against(500, 'oops', (api) async => expectLater(api.list(), throwsA(isA<ApiException>())));
  });

  for (final look in [AppLook.quiet, AppLook.hud]) {
    group('the screen, ${look.name}', () {
      late FakeTodo api;
      late StreamController<Map<String, dynamic>> events;

      Future<void> open(WidgetTester t, {Object? failure, Future<void> Function()? onTurnOn}) async {
        api = FakeTodo(DateTime.now())..listFailure = failure;
        events = StreamController.broadcast();
        addTearDown(events.close);
        await pumpHud(
          t,
          TodoScreen(api: api, onTurnOn: onTurnOn ?? () async {}, events: events.stream),
          size: phone,
          look: look,
        );
        await settle(t);
      }

      testWidgets('groups by due date, and one tick can be undone', (t) async {
        await open(t);
        final tops = [
          for (final label in ['Overdue', 'Today', 'Later', 'No date'])
            t.getTopLeft(find.textContaining(RegExp('^$label\$', caseSensitive: false)).first).dy,
        ];
        expect(tops, [...tops]..sort());
        expect(find.textContaining('Today 23:59 · reminder set · To-do'), findsOneWidget);

        await tapKey(t, 'todo-tick-rent');
        expect(find.byKey(const Key('todo-rent')), findsNothing);
        await t.tap(find.text('Undo'));
        await settle(t);
        expect(find.byKey(const Key('todo-rent')), findsOneWidget);
        expect(api.calls, ['done:rent:true', 'done:rent:false']);
      });

      testWidgets('adds quickly to the list that is open, and shows what was ticked off', (t) async {
        await open(t);
        await tapKey(t, 'todo-list-Shopping');
        expect(find.byKey(const Key('todo-rent')), findsNothing);
        await t.enterText(find.byKey(const Key('todo-quick')), ' Eggs ');
        await tapKey(t, 'todo-quick-add');
        expect(api.sent.single['title'], 'Eggs');
        expect(api.sent.single['list'], 'Shopping');
        expect(find.byKey(const Key('todo-new')), findsWidgets);
        expect(t.widget<TextField>(find.byKey(const Key('todo-quick'))).controller!.text, isEmpty);

        await tapKey(t, 'todo-tick-milk');
        await tapKey(t, 'todo-done');
        expect(find.byKey(const Key('todo-milk')), findsOneWidget);
        expect(find.byKey(const Key('todo-gift')), findsNothing);
      });

      testWidgets('the editor keeps what was typed when the server refuses, and deletes on the second press', (
        t,
      ) async {
        await open(t);
        await tapKey(t, 'todo-gift');
        await t.enterText(find.byKey(const Key('todo-title')), 'Buy a book');
        await tapKey(t, 'todo-remind');
        api.changeFailure = const TodoRefusedException('That time has already passed.');
        await tapKey(t, 'todo-save');
        expect(find.text('That time has already passed.'), findsOneWidget);
        await tapKey(t, 'todo-save');
        expect(find.byKey(const Key('todo-title')), findsNothing);
        expect(api.sent.single, containsPair('title', 'Buy a book'));
        expect(api.sent.single, containsPair('remind', true));

        await tapKey(t, 'todo-milk');
        expect(find.byKey(const Key('todo-remind')), findsNothing, reason: 'no due date, nothing to remind of');
        await tapKey(t, 'todo-delete');
        expect(api.calls, isNot(contains('delete:milk')));
        await tapKey(t, 'todo-delete');
        expect(find.byKey(const Key('todo-milk')), findsNothing);
      });

      testWidgets('a change made in chat shows without a refresh', (t) async {
        await open(t);
        api.items.add(const Todo(id: 'chat', title: 'Added in chat', list: 'To-do'));
        events.add({'type': 'task.started'});
        await settle(t);
        expect(find.text('Added in chat'), findsNothing);
        events.add({'type': 'plan.completed'});
        await settle(t);
        await t.scrollUntilVisible(find.text('Added in chat'), 80, scrollable: find.byType(Scrollable).first);
        expect(find.text('Added in chat'), findsOneWidget);
      });

      testWidgets('switched off, it can be turned on; unreachable, it keeps the list and says so', (t) async {
        await open(t, failure: const TodoOffException(), onTurnOn: () async => api.listFailure = null);
        expect(find.byKey(const Key('todo-off')), findsOneWidget);
        expect(find.byKey(const Key('todo-quick')), findsNothing);
        await tapKey(t, 'todo-enable');
        expect(find.byKey(const Key('todo-rent')), findsOneWidget);

        api.listFailure = Exception('offline');
        events.add({'type': 'plan.completed'});
        await settle(t);
        expect(find.byKey(const Key('todo-error')), findsOneWidget);
        expect(find.byKey(const Key('todo-rent')), findsOneWidget);
      });
    });
  }
}
