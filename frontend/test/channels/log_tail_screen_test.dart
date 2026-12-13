import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/channels/channel_api.dart';
import 'package:pai_mobile/channels/channel_session.dart';
import 'package:pai_mobile/channels/log_streaming.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/ui/channels/log_tail_screen.dart';
import 'package:pai_mobile/ui/channels/start_log_sheet.dart';

import 'fakes.dart';

class Env {
  final api = FakeApi();
  final sockets = <FakeSocket>[];
  FakeSocket get sock => sockets.last;
  ChannelSocket connect(Uri u) {
    final s = FakeSocket(u);
    sockets.add(s);
    return s;
  }

  ChannelSession session([String id = 'chn_0000000000000001']) => ChannelSession(
    api: api,
    channelId: id,
    connect: connect,
    notifyEvery: Duration.zero,
    backoff: const [Duration(milliseconds: 1)],
  );
}

Future<void> settle(WidgetTester t) async {
  for (var i = 0; i < 6; i++) {
    await t.pump(const Duration(milliseconds: 50));
  }
}

Future<void> open(
  WidgetTester t,
  Env env, {
  ChannelSession? session,
  Future<ChannelSession> Function()? restart,
}) async {
  await t.pumpWidget(
    MaterialApp(
      theme: ThemeData.dark(),
      home: LogTailScreen(
        api: env.api,
        session: session ?? env.session(),
        title: 'train.log',
        restart: restart,
        connect: env.connect,
      ),
    ),
  );
  await settle(t);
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

void main() {
  testWidgets('shows the live indicator, the lines, and the masking note', (tester) async {
    final env = Env();
    await open(tester, env);
    expect(find.text('CONNECTING'), findsOneWidget);
    env.sock.send(hello());
    env.sock.send(data(1, ['step 1 loss=2.1', 'step 2 loss=1.9']));
    await settle(tester);
    expect(find.text('LIVE'), findsOneWidget);
    expect(find.text('step 1 loss=2.1'), findsOneWidget);
    expect(find.text('step 2 loss=1.9'), findsOneWidget);
    expect(find.textContaining('masking is not a guarantee'), findsOneWidget);
  });

  testWidgets('skipped lines and a rotated file get a banner', (tester) async {
    final env = Env();
    await open(tester, env);
    env.sock.send(hello());
    env.sock.send(data(1, ['a'], dropped: 7));
    env.sock.send({'type': 'event', 'kind': 'rotated', 'detail': 'rotated'});
    env.sock.send({'type': 'gap', 'from_seq': 5, 'to_seq': 7});
    await settle(tester);
    expect(find.byKey(const Key('banner-dropped')), findsOneWidget);
    expect(find.textContaining('10 lines were skipped'), findsOneWidget); // 7 by the device + 3 in the gap
    expect(find.byKey(const Key('banner-rotated')), findsOneWidget);
  });

  testWidgets('pause freezes the screen while lines keep arriving; resume shows them', (tester) async {
    final env = Env();
    await open(tester, env);
    env.sock.send(hello());
    env.sock.send(data(1, ['first']));
    await settle(tester);
    await tester.tap(find.byKey(const Key('pause')));
    await settle(tester);
    env.sock.send(data(2, ['second', 'third']));
    await settle(tester);
    expect(find.text('PAUSED'), findsOneWidget);
    expect(find.text('second'), findsNothing);
    expect(find.textContaining('2 new lines are waiting'), findsOneWidget);
    await tester.tap(find.byKey(const Key('pause')));
    await settle(tester);
    expect(find.text('second'), findsOneWidget);
    expect(find.text('third'), findsOneWidget);
    expect(find.byKey(const Key('banner-paused')), findsNothing);
  });

  testWidgets('Stop asks first, then stops the log for everyone and disables the controls', (tester) async {
    final env = Env();
    await open(tester, env);
    env.sock.send(hello());
    await settle(tester);
    await tester.tap(find.byKey(const Key('stop')));
    await settle(tester);
    expect(find.text('Stop this log?'), findsOneWidget);
    await tester.tap(find.text('Keep watching'));
    await settle(tester);
    expect(env.api.stopped, isEmpty);
    await tester.tap(find.byKey(const Key('stop')));
    await settle(tester);
    await tester.tap(find.byKey(const Key('confirm-stop')));
    await settle(tester);
    expect(env.api.stopped, ['chn_0000000000000001']);
    expect(find.text('ENDED'), findsOneWidget);
    expect(find.byKey(const Key('banner-ended')), findsOneWidget);
    expect(find.byKey(const Key('start-again')), findsNothing); // you stopped it: nothing to start again
  });

  testWidgets(
    'when the server restarted the stream ends with Start again, which re-creates it and shows the new lines',
    (tester) async {
      final env = Env();
      var made = 0;
      await open(
        tester,
        env,
        restart: () async {
          made++;
          return env.session('chn_0000000000000002');
        },
      );
      env.sock.send(hello());
      env.sock.send(data(1, ['old line']));
      env.sock.send({
        'type': 'closed',
        'reason': 'server_restarted',
        'message': 'the server restarted; start the log again',
      });
      await settle(tester);
      expect(find.text('ENDED'), findsOneWidget);
      expect(find.textContaining('the server restarted; start the log again'), findsOneWidget);
      await tester.tap(find.byKey(const Key('start-again')));
      await settle(tester);
      expect(made, 1);
      expect(env.sockets.length, 2);
      expect(env.sock.uri.path, endsWith('/channels/chn_0000000000000002/stream'));
      env.sock.send(hello());
      env.sock.send(data(1, ['new line']));
      await settle(tester);
      expect(find.text('LIVE'), findsOneWidget);
      expect(find.text('new line'), findsOneWidget);
      expect(find.text('old line'), findsNothing);
    },
  );

  testWidgets('Start again that is refused shows the plain reason and stays ended', (tester) async {
    final env = Env();
    await open(
      tester,
      env,
      restart: () async => throw ChannelRefusal('Work laptop is offline: a live log needs the device to be online'),
    );
    env.sock.send(hello());
    env.sock.send({
      'type': 'closed',
      'reason': 'expired',
      'message': 'this log session ran out of time; start it again to continue',
    });
    await settle(tester);
    await tester.tap(find.byKey(const Key('start-again')));
    await settle(tester);
    expect(find.textContaining('Work laptop is offline'), findsOneWidget);
    expect(find.text('ENDED'), findsOneWidget);
  });

  testWidgets('a snapshot that finished says so and offers no Start again', (tester) async {
    final env = Env();
    await open(tester, env, restart: () async => env.session());
    env.sock.send(hello());
    env.sock.send(data(1, ['only line']));
    env.sock.send({'type': 'closed', 'reason': 'snapshot_done', 'message': 'this is the end of the saved log'});
    await settle(tester);
    expect(find.textContaining('end of the saved log'), findsOneWidget);
    expect(find.byKey(const Key('start-again')), findsNothing);
    expect(find.text('only line'), findsOneWidget);
  });

  testWidgets('a kind this app cannot show says to update the app and shows nothing from it', (tester) async {
    final env = Env();
    await open(tester, env);
    env.sock.send(hello(name: 'screen.share', version: 3));
    env.sock.send(data(1, ['pixels']));
    await settle(tester);
    expect(find.text('UNSUPPORTED'), findsOneWidget);
    expect(find.byKey(const Key('banner-unsupported')), findsOneWidget);
    expect(find.textContaining('Update the app'), findsOneWidget);
    expect(find.text('pixels'), findsNothing);
  });

  testWidgets('a dropped connection shows reconnecting, then catches up from where it was', (tester) async {
    final env = Env();
    await open(tester, env);
    env.sock.send(hello());
    env.sock.send(data(1, ['a', 'b']));
    await settle(tester);
    await env.sock.drop();
    await tester.pump(const Duration(milliseconds: 5));
    expect(find.byKey(const Key('banner-reconnecting')), findsOneWidget);
    await settle(tester);
    expect(env.sock.uri.queryParameters['from_seq'], '3');
    env.sock.send(hello());
    env.sock.send(data(3, ['c']));
    await settle(tester);
    expect(find.byKey(const Key('banner-reconnecting')), findsNothing);
    expect(find.text('c'), findsOneWidget);
  });

  testWidgets('thousands of lines stay cheap: only the visible rows are built', (tester) async {
    final env = Env();
    await open(tester, env);
    env.sock.send(hello());
    for (var b = 0; b < 30; b++) {
      env.sock.send(data(b * 100 + 1, [for (var i = 0; i < 100; i++) 'row ${b * 100 + i}']));
    }
    await settle(tester);
    expect(env.sock.closed, isFalse);
    final built = find.byType(Text).evaluate().length;
    expect(built, lessThan(120));
    expect(find.text('row 2999'), findsOneWidget); // following: the newest line is in view
  });

  testWidgets('wrap can be turned off: long lines become one ellipsised row', (tester) async {
    final env = Env();
    await open(tester, env);
    env.sock.send(hello());
    env.sock.send(data(1, ['x' * 400]));
    await settle(tester);
    Text row() => tester.widget<Text>(find.text('x' * 400));
    expect(row().softWrap, isTrue);
    await tester.tap(find.byKey(const Key('wrap')));
    await settle(tester);
    expect(row().softWrap, isFalse);
    expect(row().maxLines, 1);
  });

  testWidgets('the screen cleans up: leaving closes the socket', (tester) async {
    final env = Env();
    await open(tester, env);
    env.sock.send(hello());
    await settle(tester);
    await tester.pumpWidget(const MaterialApp(home: SizedBox()));
    await settle(tester);
    expect(env.sock.closed, isTrue);
  });

  // ------------------------------------------------------------ the start dialog
  Future<void> openDialog(WidgetTester t, Env env, {List<DeviceInfo>? devices}) async {
    final ds = devices ?? [dev('srv', 'GPU server'), dev('me', 'Laptop')];
    await t.pumpWidget(
      MaterialApp(
        theme: ThemeData.dark(),
        home: Scaffold(
          body: Builder(
            builder: (c) => TextButton(
              onPressed: () =>
                  openLiveLog(c, api: env.api, devices: () => ds, thisDeviceId: 'me', connect: env.connect),
              child: const Text('open'),
            ),
          ),
        ),
      ),
    );
    await t.tap(find.text('open'));
    await settle(t);
  }

  testWidgets('the dialog defaults to this device, checks the path, and explains the limits', (tester) async {
    final env = Env();
    await openDialog(tester, env);
    expect(find.text('Laptop'), findsWidgets);
    expect(find.textContaining('Files plugin'), findsOneWidget);
    expect(find.textContaining('not a guarantee'), findsOneWidget);
    await tester.tap(find.byKey(const Key('log-start')));
    await settle(tester);
    expect(find.textContaining('full path'), findsOneWidget);
    await tester.enterText(find.byKey(const Key('log-path')), '/home/me/../etc/passwd');
    await tester.tap(find.byKey(const Key('log-start')));
    await settle(tester);
    expect(find.textContaining('cannot contain'), findsOneWidget);
    await tester.enterText(find.byKey(const Key('log-path')), '/home/me/train.log');
    await tester.enterText(find.byKey(const Key('log-lines')), '5000');
    await tester.tap(find.byKey(const Key('log-start')));
    await settle(tester);
    expect(find.textContaining('0 to 1000'), findsOneWidget);
    expect(env.api.created, isEmpty);
  });

  testWidgets(
    'Start creates the channel with the chosen device, file, mode and extra patterns, then opens the viewer',
    (tester) async {
      final env = Env();
      await openDialog(tester, env);
      await tester.enterText(find.byKey(const Key('log-path')), '/home/me/runs/train.log');
      await tester.enterText(find.byKey(const Key('log-lines')), '50');
      await tester.enterText(find.byKey(const Key('log-extra')), 'customer=\\w+\n\n  token-\\d+  \n');
      await tester.tap(find.byKey(const Key('log-start')));
      await settle(tester);
      expect(env.api.created.single.deviceId, 'me');
      expect(env.api.created.single.params, {
        'path': '/home/me/runs/train.log',
        'follow': true,
        'backlog_lines': 50,
        'redact_extra': ['customer=\\w+', 'token-\\d+'],
      });
      expect(find.byType(LogTailScreen), findsOneWidget);
      expect(find.text('TRAIN.LOG'), findsOneWidget); // the app bar upper-cases titles
      expect(env.sock.uri.queryParameters['ticket'], 'ticket-1');
    },
  );

  testWidgets('the Last lines mode asks for a snapshot (follow: false)', (tester) async {
    final env = Env();
    await openDialog(tester, env);
    await tester.enterText(find.byKey(const Key('log-path')), '/var/log/app.log');
    await tester.tap(find.text('Last lines'));
    await settle(tester);
    await tester.tap(find.byKey(const Key('log-start')));
    await settle(tester);
    expect(env.api.created.single.params['follow'], false);
    expect(env.api.created.single.params.containsKey('redact_extra'), isFalse);
  });

  testWidgets('a refusal is shown in the server\'s plain words and no viewer opens', (tester) async {
    final env = Env();
    env.api.createError = ApiException(409, {
      'detail':
          'GPU server does not have the Files plugin: reading a file needs it. Install and enable it there first (Plugins > Files).',
    });
    await openDialog(tester, env);
    await tester.enterText(find.byKey(const Key('log-path')), '/home/me/train.log');
    await tester.tap(find.byKey(const Key('log-start')));
    await settle(tester);
    expect(find.byKey(const Key('log-error')), findsOneWidget);
    expect(find.textContaining('does not have the Files plugin'), findsOneWidget);
    expect(find.byType(LogTailScreen), findsNothing);
    expect(find.byKey(const Key('log-turn-on')), findsNothing);
  });

  testWidgets('"log streaming is turned off" offers to turn it on, then starts', (tester) async {
    final env = Env();
    env.api.createError = ApiException(409, {
      'detail': "log streaming is turned off on Laptop; turn it on in that device's settings",
    });
    await openDialog(tester, env);
    await tester.enterText(find.byKey(const Key('log-path')), '/home/me/train.log');
    await tester.tap(find.byKey(const Key('log-start')));
    await settle(tester);
    expect(find.byKey(const Key('log-turn-on')), findsOneWidget);
    env.api.createError = null;
    await tester.ensureVisible(find.byKey(const Key('log-turn-on')));
    await tester.tap(find.byKey(const Key('log-turn-on')));
    await settle(tester);
    expect(env.api.streaming, isTrue);
    expect(env.api.created.length, 1);
    expect(find.byType(LogTailScreen), findsOneWidget);
  });

  test('parsePatterns keeps one pattern per line, drops blanks, at most 10', () {
    expect(parsePatterns('a\n\n b \n'), ['a', 'b']);
    expect(parsePatterns(List.generate(15, (i) => 'p$i').join('\n')).length, 10);
    expect(parsePatterns('   '), isEmpty);
  });

  // ------------------------------------------------------------ the owner's switch
  test('log streaming is off until the backend says otherwise, and the backend value wins', () async {
    final api = FakeApi();
    final c = LogStreamingController(api: api, deviceId: 'me');
    expect(c.allowed, isFalse);
    expect(c.known, isFalse);
    api.streaming = true;
    await c.refresh();
    expect(c.allowed, isTrue);
    expect(c.known, isTrue);
    await c.set(false);
    expect(c.allowed, isFalse);
    expect(api.streaming, isFalse);
  });

  test('a failed save keeps the old value and says so in plain words', () async {
    final api = FakeApi()..streaming = true;
    final c = LogStreamingController(api: api, deviceId: 'me');
    await c.refresh();
    api.streamingError = ApiException(500, null);
    await c.set(false);
    expect(c.allowed, isTrue);
    expect(c.error, contains("Couldn't save"));
    expect(c.saving, isFalse);
  });

  test('the stream URL carries a ticket and from_seq, on ws/wss, and describeStreamUri hides the query', () {
    final api = HttpChannelApi(ApiClient(baseUrl: 'https://pai.example.com', apiPrefix: '/api/v1'));
    final u = api.streamUri('chn_0123456789abcdef', 'TICKET', 7);
    expect(u.scheme, 'wss');
    expect(u.path, '/api/v1/channels/chn_0123456789abcdef/stream');
    expect(u.queryParameters, {'ticket': 'TICKET', 'from_seq': '7'});
    expect(describeStreamUri(u).contains('TICKET'), isFalse);
    expect(
      HttpChannelApi(ApiClient(baseUrl: 'http://10.0.0.5:8000', apiPrefix: '/api/v1')).streamUri('c', 't', 0).scheme,
      'ws',
    );
  });

  test('create sends sink_supports so the server can refuse a kind the app cannot show', () async {
    final posts = <Map<String, dynamic>>[];
    final api = HttpChannelApi(_Recorder(posts));
    await api.create(deviceId: 'srv', params: {'path': '/a.log'});
    expect(posts.single['sink_supports'], ['log.tail/1']);
    expect(posts.single['device_id'], 'srv');
    expect(jsonEncode(posts.single).contains('token'), isFalse);
  });
  group('search and filter', () {
    Future<Env> withLines(WidgetTester tester) async {
      final env = Env();
      await open(tester, env);
      env.sock.send(hello());
      env.sock.send(
        data(1, ['INFO starting', 'step 1 loss=2.1', 'WARNING slow disk', 'step 2 loss=1.9', 'ERROR boom']),
      );
      await settle(tester);
      return env;
    }

    testWidgets('the search bar is hidden until asked for, and closing it clears the filter', (tester) async {
      await withLines(tester);
      expect(find.byKey(const Key('search-bar')), findsNothing);
      await tester.tap(find.byKey(const Key('search')));
      await settle(tester);
      expect(find.byKey(const Key('search-bar')), findsOneWidget);
      await tester.enterText(find.byKey(const Key('search-field')), 'step');
      await settle(tester);
      expect(find.text('INFO starting'), findsNothing);
      await tester.tap(find.byKey(const Key('search')));
      await settle(tester);
      expect(find.byKey(const Key('search-bar')), findsNothing);
      expect(find.text('INFO starting'), findsOneWidget);
    });

    testWidgets('typing filters the lines and says how many matched', (tester) async {
      await withLines(tester);
      await tester.tap(find.byKey(const Key('search')));
      await settle(tester);
      await tester.enterText(find.byKey(const Key('search-field')), 'loss');
      await settle(tester);
      expect(find.byKey(const Key('search-count')), findsOneWidget);
      expect(find.text('2 of 5 lines'), findsOneWidget);
      expect(find.textContaining('WARNING slow disk'), findsNothing);
      expect(find.textContaining('step 1 loss=2.1', findRichText: true), findsOneWidget);
    });

    testWidgets('no match says so; a new line that matches appears live', (tester) async {
      final env = await withLines(tester);
      await tester.tap(find.byKey(const Key('search')));
      await settle(tester);
      await tester.enterText(find.byKey(const Key('search-field')), 'nothing like this');
      await settle(tester);
      expect(find.byKey(const Key('log-empty')), findsOneWidget);
      expect(find.text('No line matches.'), findsOneWidget);
      await tester.enterText(find.byKey(const Key('search-field')), 'checkpoint');
      await settle(tester);
      env.sock.send(data(6, ['saved checkpoint 500']));
      await settle(tester);
      expect(find.textContaining('saved checkpoint 500', findRichText: true), findsOneWidget);
    });

    testWidgets('the level choices keep that level and worse', (tester) async {
      await withLines(tester);
      await tester.tap(find.byKey(const Key('search')));
      await settle(tester);
      await tester.tap(find.byKey(const Key('level-error')));
      await settle(tester);
      expect(find.text('ERROR boom'), findsOneWidget);
      expect(find.text('WARNING slow disk'), findsNothing);
      await tester.tap(find.byKey(const Key('level-warn')));
      await settle(tester);
      expect(find.text('WARNING slow disk'), findsOneWidget);
      expect(find.text('step 1 loss=2.1'), findsNothing);
      await tester.tap(find.byKey(const Key('level-all')));
      await settle(tester);
      expect(find.text('step 1 loss=2.1'), findsOneWidget);
    });

    testWidgets('a dangerous pattern is refused in plain words and the lines stay as they were', (tester) async {
      await withLines(tester);
      await tester.tap(find.byKey(const Key('search')));
      await settle(tester);
      await tester.tap(find.byKey(const Key('search-regex')));
      await settle(tester);
      await tester.enterText(find.byKey(const Key('search-field')), '(a+)+');
      await settle(tester);
      expect(find.textContaining('very slow'), findsOneWidget);
      expect(find.text('INFO starting'), findsOneWidget);
      expect(find.text('5 lines'), findsOneWidget);
      await tester.enterText(find.byKey(const Key('search-field')), 'ERROR|WARN');
      await settle(tester);
      expect(find.text('2 of 5 lines'), findsOneWidget);
    });

    testWidgets('Copy copies what the filter shows, not the whole buffer', (tester) async {
      await withLines(tester);
      String? copied;
      tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, (call) async {
        if (call.method == 'Clipboard.setData') copied = (call.arguments as Map)['text'] as String;
        return null;
      });
      await tester.tap(find.byKey(const Key('search')));
      await settle(tester);
      await tester.enterText(find.byKey(const Key('search-field')), 'step');
      await settle(tester);
      await tester.tap(find.byKey(const Key('copy')));
      await settle(tester);
      expect(copied, 'step 1 loss=2.1\nstep 2 loss=1.9');
    });

    testWidgets('an error line is drawn in the error colour and an info line is not', (tester) async {
      await withLines(tester);
      Color? colorOf(String t) => tester.widget<Text>(find.text(t)).style?.color;
      expect(colorOf('ERROR boom'), isNotNull);
      expect(colorOf('WARNING slow disk'), Colors.orange);
      expect(colorOf('INFO starting'), isNull);
    });
  });
}

class _Recorder extends ApiClient {
  _Recorder(this.posts) : super(baseUrl: 'http://x', apiPrefix: '/api/v1');
  final List<Map<String, dynamic>> posts;
  @override
  Future<dynamic> post(String path, Map<String, dynamic> body, {Map<String, String>? headers}) async {
    posts.add(body);
    return {'id': 'chn_0000000000000009'};
  }
}
