import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/channels/channel_session.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/ui/channels/log_tail_screen.dart';
import 'package:pai_mobile/ui/watches/watches_screen.dart';
import 'package:pai_mobile/watch/watch_api.dart';

import '../channels/fakes.dart';

Map<String, dynamic> raw(String id, String status,
        {String condition = 'ok', String? log = '/home/me/runs/train.log', String device = 'srv', String summary = ''}) =>
    {
      'id': id,
      'name': 'Training $id',
      'device_id': device,
      'status': status,
      'condition': condition,
      'summary': summary,
      'spec': {if (log != null) 'log': {'path': log}, 'process': {'name': 'python3'}},
      'created_at': '2026-12-01T10:00:00+00:00',
    };

class FakeWatchApi implements WatchApi {
  FakeWatchApi(this.rows);
  List<Map<String, dynamic>> rows;
  final stopped = <String>[];
  final removed = <String>[];
  bool failList = false;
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
  Future<void> remove(String id) async {
    removed.add(id);
    rows.removeWhere((r) => r['id'] == id);
  }
}

DeviceInfo dev(String id, String name) => DeviceInfo(
    id: id, name: name, appVersion: '1', runtimeVersion: '1', platform: 'linux', osVersion: '1', architecture: 'x86_64',
    deviceType: 'server', status: 'online', capabilities: const [], metadata: const {});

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
  await t.pumpWidget(MaterialApp(
      theme: ThemeData.dark(),
      home: WatchesScreen(
          api: env.watches,
          channels: env.channels,
          devices: () => [dev('srv', 'GPU server')],
          connect: env.connect,
          fallbackPoll: const Duration(hours: 1))));
  await settle(t);
}

void main() {
  test('a watch row is parsed defensively and a broken one is dropped, never guessed at', () {
    final w = WatchView.tryParse(raw('wch_1', 'active'))!;
    expect(w.logPath, '/home/me/runs/train.log');
    expect(w.isRunning, isTrue);
    expect(w.hasLog, isTrue);
    expect(WatchView.tryParse(raw('wch_2', 'finished', log: null))!.hasLog, isFalse);
    for (final bad in [null, 'x', <String, dynamic>{}, {'id': 'a'}, {'device_id': 'd'}, {'id': '', 'device_id': 'd'}, {'id': 5, 'device_id': 'd'}]) {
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
    expect(find.byKey(const Key('watches-not-covered')), findsOneWidget);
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
    expect(env.channels.created.single.params, {'path': '/home/me/runs/train.log', 'follow': true, 'backlog_lines': 200});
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
    env.channels.createError = ApiException(409, {'detail': 'GPU server is offline: a live log needs the device to be online'});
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
    env.channels.createError = ApiException(409, {'detail': "log streaming is turned off on GPU server; turn it on in that device's settings"});
    await open(tester, env);
    await tester.tap(find.byKey(const Key('show-log-wch_1')));
    await settle(tester);
    env.channels.createError = null;
    await tester.tap(find.byKey(const Key('turn-on-streaming')));
    await settle(tester);
    expect(env.channels.streaming, isTrue);
    expect(find.byType(LogTailScreen), findsOneWidget);
  });

  testWidgets('Stop watching and Remove call the backend; only the right buttons appear for each state', (tester) async {
    final env = Env([raw('wch_1', 'active'), raw('wch_2', 'finished')]);
    await open(tester, env);
    expect(find.byKey(const Key('stop-wch_1')), findsOneWidget);
    expect(find.byKey(const Key('remove-wch_1')), findsNothing);
    expect(find.byKey(const Key('stop-wch_2')), findsNothing);
    expect(find.byKey(const Key('remove-wch_2')), findsOneWidget);
    await tester.tap(find.byKey(const Key('stop-wch_1')));
    await settle(tester);
    expect(env.watches.stopped, ['wch_1']);
    expect(find.byKey(const Key('remove-wch_1')), findsOneWidget);              // now it is over, so it can be removed
    await tester.tap(find.byKey(const Key('remove-wch_2')));
    await settle(tester);
    expect(env.watches.removed, ['wch_2']);
    expect(find.text('Training wch_2'), findsNothing);
  });
}
