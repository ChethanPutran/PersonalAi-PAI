import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/channels/channel_session.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/ui/channels/log_tail_screen.dart';
import 'package:pai_mobile/ui/watches/watches_screen.dart';
import 'package:pai_mobile/watch/watch_api.dart';

import '../channels/fakes.dart';

Map<String, dynamic> raw(
  String id,
  String status, {
  String condition = 'ok',
  String? log = '/home/me/runs/train.log',
  String device = 'srv',
  String summary = '',
}) => {
  'id': id,
  'name': 'Training $id',
  'device_id': device,
  'status': status,
  'condition': condition,
  'summary': summary,
  'spec': {
    if (log != null) 'log': {'path': log},
    'process': {'name': 'python3'},
  },
  'created_at': '2026-12-01T10:00:00+00:00',
};

class FakeWatchApi implements WatchApi {
  FakeWatchApi(this.rows);
  List<Map<String, dynamic>> rows;
  final stopped = <String>[];
  final removed = <String>[];
  bool failList = false;
  final contextSet = <String, bool>{};
  FailureContext saved = const FailureContext(lines: []);
  bool failContext = false;
  @override
  Future<List<WatchView>> list() async {
    if (failList) throw ApiException(500, null);
    return [for (final r in rows) ?WatchView.tryParse(r)];
  }

  @override
  Future<void> stop(String id) async {
    stopped.add(id);
    for (final r in rows) {
      if (r['id'] == id) r['status'] = 'stopped';
    }
  }

  @override
  Future<void> setFailureContext(String id, bool enabled) async {
    if (failContext) throw ApiException(500, null);
    contextSet[id] = enabled;
    for (final r in rows) {
      if (r['id'] == id) r['failure_context'] = {'enabled': enabled, 'saved': false, 'noted': false};
    }
  }

  @override
  Future<FailureContext> failureContext(String id) async => saved;

  @override
  Future<void> remove(String id) async {
    removed.add(id);
    rows.removeWhere((r) => r['id'] == id);
  }
}

DeviceInfo dev(String id, String name) => DeviceInfo(
  id: id,
  name: name,
  appVersion: '1',
  runtimeVersion: '1',
  platform: 'linux',
  osVersion: '1',
  architecture: 'x86_64',
  deviceType: 'server',
  status: 'online',
  capabilities: const [],
  metadata: const {},
);

class Env {
  Env(List<Map<String, dynamic>> rows) : watches = FakeWatchApi(rows);
  final FakeWatchApi watches;
  final channels = FakeApi();
  final sockets = <FakeSocket>[];
  ChannelSocket connect(Uri u) {
    final s = FakeSocket(u);
    sockets.add(s);
    return s;
  }
}

Future<void> settle(WidgetTester t) async {
  for (var i = 0; i < 6; i++) {
    await t.pump(const Duration(milliseconds: 50));
  }
}

Future<void> open(WidgetTester t, Env env) async {
  await t.pumpWidget(
    MaterialApp(
      theme: ThemeData.dark(),
      home: WatchesScreen(
        api: env.watches,
        channels: env.channels,
        devices: () => [dev('srv', 'GPU server')],
        connect: env.connect,
        fallbackPoll: const Duration(hours: 1),
      ),
    ),
  );
  await settle(t);
}

void main() {
  test('a watch row is parsed defensively and a broken one is dropped, never guessed at', () {
    final w = WatchView.tryParse(raw('wch_1', 'active'))!;
    expect(w.logPath, '/home/me/runs/train.log');
    expect(w.isRunning, isTrue);
    expect(w.hasLog, isTrue);
    expect(WatchView.tryParse(raw('wch_2', 'finished', log: null))!.hasLog, isFalse);
    for (final bad in [
      null,
      'x',
      <String, dynamic>{},
      {'id': 'a'},
      {'device_id': 'd'},
      {'id': '', 'device_id': 'd'},
      {'id': 5, 'device_id': 'd'},
    ]) {
      expect(WatchView.tryParse(bad), isNull);
    }
    final odd = WatchView.tryParse({'id': 'w', 'device_id': 'd', 'spec': 'nope', 'status': 5, 'name': ''})!;
    expect(odd.hasLog, isFalse);
    expect(odd.status, 'active');
    expect(odd.name, 'Watch');
  });

  test('a running watch asks for a live log, a finished one for a snapshot, a process-only watch for nothing', () {
    final live = logRequestFor(WatchView.tryParse(raw('a', 'active'))!)!;
    expect(live.params, {'path': '/home/me/runs/train.log', 'follow': true, 'backlog_lines': 200});
    expect(live.live, isTrue);
    expect(live.title, 'train.log');
    for (final s in ['finished', 'error', 'stopped', 'expired']) {
      final snap = logRequestFor(WatchView.tryParse(raw('b', s))!)!;
      expect(snap.params['follow'], false);
      expect(snap.live, isFalse);
    }
    expect(logRequestFor(WatchView.tryParse(raw('c', 'active', log: null))!), isNull);
  });

  testWidgets('lists the watches with their device, status and summary; Failed stands out', (tester) async {
    final env = Env([
      raw('wch_1', 'active', summary: 'LLM training is running (up 3 h) · step 4200'),
      raw('wch_2', 'error', summary: 'Failed: CUDA out of memory'),
      raw('wch_3', 'active', condition: 'stalled'),
    ]);
    await open(tester, env);
    expect(find.text('GPU server'), findsNWidgets(3));
    expect(find.text('Running'), findsOneWidget);
    expect(find.text('Failed'), findsOneWidget);
    expect(find.text('Stalled'), findsOneWidget);
    expect(find.textContaining('step 4200'), findsOneWidget);
    expect(find.textContaining('CUDA out of memory'), findsOneWidget);
    expect(
      find.byKey(const Key('watches-not-covered'), skipOffstage: false),
      findsOneWidget,
    ); // may be scrolled out of view
  });

  testWidgets('an empty list tells you how to start a watch', (tester) async {
    await open(tester, Env([]));
    expect(find.text('Nothing is being watched'), findsOneWidget);
    expect(find.textContaining('Ask PAI'), findsOneWidget);
    expect(find.byKey(const Key('watches-not-covered')), findsNothing);
  });

  testWidgets('a load failure says so in plain words', (tester) async {
    final env = Env([])..watches.failList = true;
    await open(tester, env);
    expect(find.byKey(const Key('watches-error')), findsOneWidget);
    expect(find.text('Nothing is being watched'), findsNothing);
  });

  testWidgets('Show log on a running watch opens a LIVE log on that device and file', (tester) async {
    final env = Env([raw('wch_1', 'active')]);
    await open(tester, env);
    expect(find.text('Show log (live)'), findsOneWidget);
    await tester.tap(find.byKey(const Key('show-log-wch_1')));
    await settle(tester);
    expect(env.channels.created.single.deviceId, 'srv');
    expect(env.channels.created.single.params, {
      'path': '/home/me/runs/train.log',
      'follow': true,
      'backlog_lines': 200,
    });
    expect(find.byType(LogTailScreen), findsOneWidget);
    expect(find.text('TRAIN.LOG'), findsOneWidget);
    env.sockets.last.send(hello());
    env.sockets.last.send(data(1, ['step 4200 loss=1.83']));
    await settle(tester);
    expect(find.text('step 4200 loss=1.83'), findsOneWidget);
    expect(find.text('LIVE'), findsOneWidget);
  });

  testWidgets('Show log on a failed watch opens a SNAPSHOT: the end of the file, then it is over', (tester) async {
    final env = Env([raw('wch_2', 'error')]);
    await open(tester, env);
    expect(find.text('Show log'), findsOneWidget);
    await tester.tap(find.byKey(const Key('show-log-wch_2')));
    await settle(tester);
    expect(env.channels.created.single.params['follow'], false);
    env.sockets.last.send(hello());
    env.sockets.last.send(data(1, ['Traceback (most recent call last):', 'RuntimeError: CUDA out of memory']));
    env.sockets.last.send({'type': 'closed', 'reason': 'snapshot_done', 'message': 'this is the end of the saved log'});
    await settle(tester);
    expect(find.textContaining('CUDA out of memory'), findsOneWidget);
    expect(find.textContaining('end of the saved log'), findsOneWidget);
    expect(find.byKey(const Key('start-again')), findsNothing);
  });

  testWidgets('a watch with no log file offers no Show log', (tester) async {
    await open(tester, Env([raw('wch_4', 'active', log: null)]));
    expect(find.byKey(const Key('show-log-wch_4')), findsNothing);
    expect(find.byKey(const Key('watches-not-covered')), findsNothing);
  });

  testWidgets('a refusal is explained in plain words and no viewer opens', (tester) async {
    final env = Env([raw('wch_1', 'active')]);
    env.channels.createError = ApiException(409, {
      'detail': 'GPU server is offline: a live log needs the device to be online',
    });
    await open(tester, env);
    await tester.tap(find.byKey(const Key('show-log-wch_1')));
    await settle(tester);
    expect(find.text("Can't show this log"), findsOneWidget);
    expect(find.textContaining('GPU server is offline'), findsOneWidget);
    expect(find.byType(LogTailScreen), findsNothing);
    expect(find.byKey(const Key('turn-on-streaming')), findsNothing);
  });

  testWidgets('"log streaming is turned off" offers to turn it on and then opens the log', (tester) async {
    final env = Env([raw('wch_1', 'active')]);
    env.channels.createError = ApiException(409, {
      'detail': "log streaming is turned off on GPU server; turn it on in that device's settings",
    });
    await open(tester, env);
    await tester.tap(find.byKey(const Key('show-log-wch_1')));
    await settle(tester);
    env.channels.createError = null;
    await tester.tap(find.byKey(const Key('turn-on-streaming')));
    await settle(tester);
    expect(env.channels.streaming, isTrue);
    expect(find.byType(LogTailScreen), findsOneWidget);
  });

  testWidgets('Stop watching and Remove call the backend; only the right buttons appear for each state', (
    tester,
  ) async {
    final env = Env([raw('wch_1', 'active'), raw('wch_2', 'finished')]);
    await open(tester, env);
    expect(find.byKey(const Key('stop-wch_1')), findsOneWidget);
    expect(find.byKey(const Key('remove-wch_1')), findsNothing);
    expect(find.byKey(const Key('stop-wch_2')), findsNothing);
    expect(find.byKey(const Key('remove-wch_2')), findsOneWidget);
    await tester.tap(find.byKey(const Key('stop-wch_1')));
    await settle(tester);
    expect(env.watches.stopped, ['wch_1']);
    expect(find.byKey(const Key('remove-wch_1')), findsOneWidget); // now it is over, so it can be removed
    await tester.tap(find.byKey(const Key('remove-wch_2')));
    await settle(tester);
    expect(env.watches.removed, isEmpty); // asked first
    await tester.tap(find.byKey(const Key('destructive-cancel')));
    await settle(tester);
    expect(env.watches.removed, isEmpty);
    await tester.tap(find.byKey(const Key('remove-wch_2')));
    await settle(tester);
    await tester.tap(find.byKey(const Key('destructive-confirm')));
    await settle(tester);
    expect(env.watches.removed, ['wch_2']);
    expect(find.text('Training wch_2'), findsNothing);
  });

  test('the failure-context state is parsed defensively, and off when the server says nothing', () {
    final none = WatchView.tryParse(raw('a', 'active'))!;
    expect([none.contextEnabled, none.contextSaved, none.contextNoted, none.contextLines], [false, false, false, 20]);
    final on = WatchView.tryParse({
      ...raw('b', 'error'),
      'spec': {
        'log': {'path': '/x.log'},
        'context_on_failure': true,
        'context_lines': 7,
      },
      'failure_context': {'enabled': true, 'saved': true, 'noted': false},
    })!;
    expect([on.contextEnabled, on.contextSaved, on.contextLines, on.hasSavedContext], [true, true, 7, true]);
    final junk = WatchView.tryParse({...raw('c', 'error'), 'failure_context': 'nope'})!;
    expect(junk.contextEnabled || junk.contextSaved || junk.hasSavedContext, isFalse);
    final ctx = FailureContext.parse({
      'lines': ['a', 5, 'b'],
      'note': '',
      'captured_at': 'x',
      'expires_at': '2026-12-09T10:00:00+00:00',
    });
    expect(ctx.lines, ['a', 'b']);
    expect(ctx.note, isNull);
    expect(ctx.capturedAt, isNull);
    expect(ctx.expiresAt, isNotNull);
    expect(FailureContext.parse(null).lines, isEmpty);
  });

  testWidgets('a running watch with a log offers the switch with a plain consent line, off by default', (tester) async {
    await open(tester, Env([raw('wch_1', 'active'), raw('wch_2', 'active', log: null), raw('wch_3', 'finished')]));
    final sw = tester.widget<SwitchListTile>(find.byKey(const Key('context-switch-wch_1')));
    expect(sw.value, isFalse);
    expect(find.textContaining('last 20 lines of its log are copied to the server'), findsOneWidget);
    expect(find.textContaining('secrets hidden first'), findsOneWidget);
    expect(find.byKey(const Key('context-switch-wch_2')), findsNothing); // no log file: nothing to keep
    expect(find.byKey(const Key('context-switch-wch_3')), findsNothing); // over: cannot be changed
  });

  testWidgets('turning the switch on and off calls the backend and shows the new state', (tester) async {
    final env = Env([raw('wch_1', 'active')]);
    await open(tester, env);
    await tester.tap(find.byKey(const Key('context-switch-wch_1')));
    await settle(tester);
    expect(env.watches.contextSet, {'wch_1': true});
    expect(tester.widget<SwitchListTile>(find.byKey(const Key('context-switch-wch_1'))).value, isTrue);
    await tester.tap(find.byKey(const Key('context-switch-wch_1')));
    await settle(tester);
    expect(env.watches.contextSet, {'wch_1': false});
  });

  testWidgets('a failed change says so and leaves the switch where it was', (tester) async {
    final env = Env([raw('wch_1', 'active')])..watches.failContext = true;
    await open(tester, env);
    await tester.tap(find.byKey(const Key('context-switch-wch_1')));
    await settle(tester);
    expect(find.textContaining("Couldn't change that setting"), findsOneWidget);
    expect(tester.widget<SwitchListTile>(find.byKey(const Key('context-switch-wch_1'))).value, isFalse);
  });

  testWidgets('a failed watch with saved lines opens them, with when they are deleted', (tester) async {
    final env = Env([
      {
        ...raw('wch_2', 'error'),
        'failure_context': {'enabled': true, 'saved': true, 'noted': false},
      },
      raw('wch_3', 'error'),
    ]);
    env.watches.saved = FailureContext(
      lines: const ['step 9', 'RuntimeError: CUDA out of memory'],
      expiresAt: DateTime.utc(2026, 12, 9, 10, 0),
    );
    await open(tester, env);
    expect(find.byKey(const Key('saved-lines-wch_3')), findsNothing); // nothing was saved there
    await tester.tap(find.byKey(const Key('saved-lines-wch_2')));
    await settle(tester);
    expect(find.textContaining('CUDA out of memory'), findsOneWidget);
    expect(find.byKey(const Key('saved-expiry')), findsOneWidget);
    expect(find.textContaining('then deleted'), findsOneWidget);
  });

  testWidgets('when the device could not save the lines, the reason is shown, not silence', (tester) async {
    final env = Env([
      {
        ...raw('wch_2', 'error'),
        'failure_context': {'enabled': true, 'saved': false, 'noted': true},
      },
    ]);
    env.watches.saved = const FailureContext(lines: [], note: 'not saved: no folder is allowed in the Files plugin');
    await open(tester, env);
    await tester.tap(find.byKey(const Key('saved-lines-wch_2')));
    await settle(tester);
    expect(find.byKey(const Key('saved-note')), findsOneWidget);
    expect(find.textContaining('no folder is allowed'), findsOneWidget);
    expect(find.byKey(const Key('saved-lines')), findsNothing);
  });

  testWidgets('lines that were already deleted say so', (tester) async {
    final env = Env([
      {
        ...raw('wch_2', 'error'),
        'failure_context': {'enabled': true, 'saved': true, 'noted': false},
      },
    ]);
    await open(tester, env); // the fake now returns nothing
    await tester.tap(find.byKey(const Key('saved-lines-wch_2')));
    await settle(tester);
    expect(find.byKey(const Key('saved-empty')), findsOneWidget);
  });
}
