import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/channels/channel_api.dart';
import 'package:pai_mobile/channels/channel_frames.dart';
import 'package:pai_mobile/channels/channel_session.dart';
import 'package:pai_mobile/core/api/api_client.dart';

import 'fakes.dart';

class Rig {
  Rig({int maxLines = 5000, int maxFailures = 8}) {
    session = ChannelSession(
      api: api,
      channelId: 'chn_0123456789abcdef',
      connect: (u) {
        final s = FakeSocket(u);
        sockets.add(s);
        return s;
      },
      notifyEvery: Duration.zero,
      backoff: const [Duration(milliseconds: 1)],
      maxLines: maxLines,
      maxFailures: maxFailures,
    );
  }
  final api = FakeApi();
  final sockets = <FakeSocket>[];
  late final ChannelSession session;
  FakeSocket get sock => sockets.last;
  List<String> get texts => session.lines.map((l) => l.text).toList();

  Future<void> open() async {
    await session.start();
    await pump();
  }

  Future<void> pump() => Future<void>.delayed(const Duration(milliseconds: 20));
}

void main() {
  test('opens with a ticket in the URL (never the login token) and starts from 0', () async {
    final r = Rig();
    await r.open();
    expect(r.sock.uri.toString(), 'ws://h/api/v1/channels/chn_0123456789abcdef/stream?ticket=ticket-1&from_seq=0');
    expect(r.session.phase, SessionPhase.connecting);
    r.sock.send(hello());
    await r.pump();
    expect(r.session.phase, SessionPhase.live);
  });

  test('lines arrive in order with their sequence numbers; a replay overlap is ignored', () async {
    final r = Rig();
    await r.open();
    r.sock.send(hello());
    r.sock.send(data(1, ['a', 'b', 'c']));
    r.sock.send(data(2, ['b', 'c', 'd'])); // overlaps 2 and 3
    r.sock.send(data(1, ['a'])); // a full duplicate
    await r.pump();
    expect(r.texts, ['a', 'b', 'c', 'd']);
    expect(r.session.lastSeq, 4);
    expect(r.session.lines.map((l) => l.seq), [1, 2, 3, 4]);
  });

  test('a gap says exactly how many lines were missed and later data continues after it', () async {
    final r = Rig();
    await r.open();
    r.sock.send(hello(oldest: 7, latest: 9));
    r.sock.send({'type': 'gap', 'from_seq': 3, 'to_seq': 6});
    r.sock.send(data(7, ['x', 'y', 'z']));
    await r.pump();
    expect(r.session.missedLines, 4);
    expect(r.texts, ['x', 'y', 'z']);
    expect(r.session.notices.first.detail, contains('4 lines were missed'));
  });

  test('lines the device dropped are counted, bad items are counted and never shown', () async {
    final r = Rig();
    await r.open();
    r.sock.send(hello());
    r.sock.send({
      'type': 'data',
      'first_seq': 1,
      'dropped': 5,
      'items': [
        {'text': 'ok', 'ts': 1.0},
        {'nope': 1},
        {'text': 5, 'ts': 1.0},
        {'text': 'also ok', 'ts': 2},
      ],
    });
    await r.pump();
    expect(r.texts, ['ok', 'also ok']);
    expect(r.session.droppedByDevice, 5);
    expect(r.session.badItems, 2);
    expect(r.session.lastSeq, 4); // the bad items still used their sequence numbers
  });

  test('garbage frames are ignored and never break the stream', () async {
    final r = Rig();
    await r.open();
    r.sock.send(hello());
    for (final junk in [
      'not json',
      '{"type":"nope"}',
      '[]',
      '{"type":"data","first_seq":0,"items":[]}',
      '{"type":"data","first_seq":"1","items":[]}',
    ]) {
      r.sock.raw(junk);
    }
    r.sock.raw(<int>[0xff, 0xfe]);
    r.sock.send(data(1, ['still works']));
    await r.pump();
    expect(r.texts, ['still works']);
    expect(r.session.phase, SessionPhase.live);
  });

  test('an unknown kind or a newer version is never rendered: the viewer detaches with an update message', () async {
    for (final h in [hello(name: 'screen.share'), hello(version: 2)]) {
      final r = Rig();
      await r.open();
      r.sock.send(h);
      r.sock.send(data(1, ['secret screen text']));
      await r.pump();
      expect(r.session.phase, SessionPhase.unsupported);
      expect(r.session.endedMessage, contains('Update the app'));
      expect(r.texts, isEmpty);
      expect(r.sock.closed, isTrue);
      expect(r.sockets.length, 1); // and it does not reconnect
    }
  });

  test('closed: the server message is shown and nothing reconnects', () async {
    final r = Rig();
    await r.open();
    r.sock.send(hello());
    r.sock.send({
      'type': 'closed',
      'reason': 'server_restarted',
      'message': 'the server restarted; start the log again',
    });
    await r.pump();
    expect(r.session.phase, SessionPhase.ended);
    expect(r.session.endedReason, 'server_restarted');
    expect(r.session.endedMessage, 'the server restarted; start the log again');
    await r.sock.drop();
    await r.pump();
    expect(r.sockets.length, 1);
    expect(canStartAgain('server_restarted'), isTrue);
    expect(canStartAgain('snapshot_done'), isFalse);
    expect(canStartAgain('user_closed'), isFalse);
  });

  test('a dropped connection reconnects with a fresh ticket and resumes from the last sequence + 1', () async {
    final r = Rig();
    await r.open();
    r.sock.send(hello());
    r.sock.send(data(1, ['a', 'b', 'c']));
    await r.pump();
    await r.sock.drop();
    await r.pump();
    expect(r.session.phase, SessionPhase.reconnecting);
    expect(r.sockets.length, 2);
    expect(r.sock.uri.queryParameters, {'ticket': 'ticket-2', 'from_seq': '4'});
    r.sock.send(hello());
    r.sock.send(data(4, ['d']));
    await r.pump();
    expect(r.texts, ['a', 'b', 'c', 'd']);
    expect(r.session.phase, SessionPhase.live);
  });

  test('close code 4409 (ahead of the server) restarts from 0; 4404 ends it as gone', () async {
    final r = Rig();
    await r.open();
    r.sock.send(hello());
    r.sock.send(data(1, ['a']));
    await r.pump();
    await r.sock.drop(4409);
    await r.pump();
    expect(r.sock.uri.queryParameters['from_seq'], '0');
    await r.sock.drop(4404);
    await r.pump();
    expect(r.session.phase, SessionPhase.ended);
    expect(r.session.endedMessage, contains('no longer exists'));
  });

  test('it gives up after repeated failures and says so', () async {
    final r = Rig(maxFailures: 3);
    await r.open();
    for (var i = 0; i < 5 && !r.session.ended; i++) {
      await r.sock.drop();
      await r.pump();
    }
    expect(r.session.phase, SessionPhase.lost);
    expect(r.session.problem, contains('Lost the connection'));
  });

  test('a failed ticket call retries, and a channel that is gone ends it', () async {
    final r = Rig();
    r.api.ticketError = ApiException(500, {'detail': 'boom'});
    await r.session.start();
    expect(r.session.phase, SessionPhase.reconnecting);
    r.api.ticketError = null;
    await r.pump();
    expect(r.sockets.length, 1);

    final gone = Rig();
    gone.api.ticketError = ApiException(404, {'detail': 'channel not found'});
    await gone.session.start();
    expect(gone.session.phase, SessionPhase.ended);
  });

  test('the buffer is bounded: the oldest lines go, the newest stay', () async {
    final r = Rig(maxLines: 100);
    await r.open();
    r.sock.send(hello());
    for (var b = 0; b < 20; b++) {
      r.sock.send(data(b * 50 + 1, [for (var i = 0; i < 50; i++) 'l${b * 50 + i}']));
    }
    await r.pump();
    expect(r.session.lines.length, lessThanOrEqualTo(600));
    expect(r.texts.last, 'l999');
    expect(r.session.lines.first.seq, greaterThan(300));
  });

  test('pause freezes the view while lines keep arriving, resume catches up', () async {
    final r = Rig();
    await r.open();
    r.sock.send(hello());
    r.sock.send(data(1, ['a', 'b']));
    await r.pump();
    r.session.pause();
    r.sock.send(data(3, ['c', 'd', 'e']));
    await r.pump();
    expect(r.texts, ['a', 'b']);
    expect(r.session.paused, isTrue);
    expect(r.session.newWhilePaused, 3);
    r.session.resume();
    expect(r.texts, ['a', 'b', 'c', 'd', 'e']);
    expect(r.session.newWhilePaused, 0);
  });

  test('rotation and other events become notices', () async {
    final r = Rig();
    await r.open();
    r.sock.send(hello());
    r.sock.send({'type': 'event', 'kind': 'rotated', 'detail': 'the log was rotated; following the new file'});
    r.sock.send({'type': 'event', 'kind': 'file_missing', 'detail': 'gone'});
    await r.pump();
    expect(r.session.rotations, 1);
    expect(r.session.notices.map((n) => n.kind), ['rotated', 'file_missing']);
  });

  test('stop closes the channel for everyone and ends the session', () async {
    final r = Rig();
    await r.open();
    r.sock.send(hello());
    await r.pump();
    await r.session.stop();
    expect(r.api.stopped, ['chn_0123456789abcdef']);
    expect(r.session.phase, SessionPhase.ended);
    expect(r.session.endedReason, 'user_closed');
    await r.sock.drop();
    await r.pump();
    expect(r.sockets.length, 1);
  });

  test('UI updates are coalesced however many frames arrive', () async {
    final api = FakeApi();
    final sockets = <FakeSocket>[];
    final s = ChannelSession(
      api: api,
      channelId: 'chn_0123456789abcdef',
      connect: (u) => (sockets..add(FakeSocket(u))).last,
      notifyEvery: const Duration(milliseconds: 80),
    );
    var rebuilds = 0;
    s.addListener(() => rebuilds++);
    await s.start();
    sockets.last.send(hello());
    for (var b = 0; b < 200; b++) {
      sockets.last.send(data(b + 1, ['line $b']));
    }
    await Future<void>.delayed(const Duration(milliseconds: 30));
    expect(s.lines.length, 200);
    expect(rebuilds, lessThanOrEqualTo(2));
    s.dispose();
  });

  test('sink_supports lists exactly the kinds the app can render', () {
    expect(sinkSupports, ['log.tail/1']);
    expect(canRender('log.tail', 1), isTrue);
    expect(canRender('log.tail', 2), isFalse);
    expect(canRender('table.view', 1), isFalse);
  });

  test('refusals use the server\'s plain words, with fallbacks', () {
    expect(
      refusalFrom(
        ApiException(409, {'detail': 'Work laptop is offline: a live log needs the device to be online'}),
      ).message,
      contains('is offline'),
    );
    expect(refusalFrom(ApiException(404, null)).message, contains('not found'));
    expect(refusalFrom(StateError('x')).message, contains('Check your connection'));
  });
}
