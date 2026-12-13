// lib/channels/channel_frames.dart
//
// What the subscriber WebSocket sends (design section 6, "Server -> subscriber") as typed values, and the renderer
// registry: which `name/version` kinds this app can show. Parsing is strict and never throws: a frame that does not
// match is dropped by the caller, never rendered by guessing.
import 'package:flutter/foundation.dart';

/// The kinds this app can render, as `name/version`. The log viewer registers `log.tail/1`. Sent as `sink_supports`
/// when a channel is created, so the server refuses a kind this app could not show.
const Set<String> kSupportedKinds = {'log.tail/1'};

List<String> get sinkSupports => kSupportedKinds.toList()..sort();

bool canRender(String name, int version) => kSupportedKinds.contains('$name/$version');

@immutable
class LogLine {
  const LogLine(this.seq, this.text, this.ts);
  final int seq;
  final String text;
  final double ts;
}

sealed class ChannelFrame {
  const ChannelFrame();
}

class HelloFrame extends ChannelFrame {
  const HelloFrame({
    required this.kindName,
    required this.kindVersion,
    required this.state,
    required this.oldestSeq,
    required this.latestSeq,
  });
  final String kindName;
  final int kindVersion;
  final String state;
  final int oldestSeq;
  final int latestSeq;
}

class DataFrame extends ChannelFrame {
  const DataFrame({required this.firstSeq, required this.items, required this.bad, required this.dropped});
  final int firstSeq;

  /// Items that match `log.tail/1`, with `null` for one that does not (its sequence number is still consumed).
  final List<({String text, double ts})?> items;
  final int bad;
  final int dropped;
}

class GapFrame extends ChannelFrame {
  const GapFrame(this.fromSeq, this.toSeq);
  final int fromSeq;
  final int toSeq;
  int get count => toSeq - fromSeq + 1;
}

class EventFrame extends ChannelFrame {
  const EventFrame(this.kind, this.detail);
  final String kind;
  final String detail;
}

class StateFrame extends ChannelFrame {
  const StateFrame(this.state, this.detail);
  final String state;
  final String detail;
}

class ClosedFrame extends ChannelFrame {
  const ClosedFrame(this.reason, this.message);
  final String reason;
  final String message;
}

bool _isInt(Object? v) => v is int;

/// One decoded JSON frame, or `null` when it is not a valid frame of a known type.
ChannelFrame? parseFrame(Object? raw) {
  if (raw is! Map) return null;
  switch (raw['type']) {
    case 'hello':
      final kind = raw['kind'];
      final oldest = raw['oldest_seq'], latest = raw['latest_seq'];
      if (kind is! Map || kind['name'] is! String || !_isInt(kind['version']) || !_isInt(oldest) || !_isInt(latest)) {
        return null;
      }
      final channel = raw['channel'];
      return HelloFrame(
        kindName: kind['name'] as String,
        kindVersion: kind['version'] as int,
        state: channel is Map && channel['state'] is String ? channel['state'] as String : '',
        oldestSeq: oldest as int,
        latestSeq: latest as int,
      );
    case 'data':
      final first = raw['first_seq'], items = raw['items'];
      if (!_isInt(first) || (first as int) < 1 || items is! List) return null;
      var bad = 0;
      final out = <({String text, double ts})?>[];
      for (final it in items) {
        if (it is Map && it['text'] is String && it['ts'] is num) {
          out.add((text: it['text'] as String, ts: (it['ts'] as num).toDouble()));
        } else {
          out.add(null); // dropped and counted, never shown
          bad++;
        }
      }
      final dropped = raw['dropped'];
      return DataFrame(
        firstSeq: first,
        items: out,
        bad: bad,
        dropped: _isInt(dropped) && (dropped as int) > 0 ? dropped : 0,
      );
    case 'gap':
      final from = raw['from_seq'], to = raw['to_seq'];
      if (!_isInt(from) || !_isInt(to) || (from as int) < 1 || (to as int) < from) return null;
      return GapFrame(from, to);
    case 'event':
      if (raw['kind'] is! String) return null;
      return EventFrame(raw['kind'] as String, raw['detail'] is String ? raw['detail'] as String : '');
    case 'state':
      if (raw['state'] is! String) return null;
      return StateFrame(raw['state'] as String, raw['detail'] is String ? raw['detail'] as String : '');
    case 'closed':
      if (raw['reason'] is! String) return null;
      return ClosedFrame(raw['reason'] as String, raw['message'] is String ? raw['message'] as String : '');
  }
  return null;
}

/// Why a stream ended, as the viewer says it (the server's `message` is preferred when present).
String closedHeadline(String reason) => switch (reason) {
  'user_closed' => 'You stopped this log.',
  'snapshot_done' => 'End of the saved log.',
  'no_subscribers' => 'Stopped: nobody was watching.',
  'expired' => 'This log session ran out of time.',
  'server_restarted' || 'server_stopping' => 'Stream ended (the server restarted).',
  'streaming_disabled' => 'Log streaming was turned off on that device.',
  'too_slow' => 'You could not keep up with this log, so it was closed.',
  'lease_expired' => 'The device stopped reading because it lost the server.',
  _ => 'The device could not keep reading the file.',
};

/// Reasons after which "Start again" makes sense (the source is simply gone; the same request can be made again).
bool canStartAgain(String reason) =>
    reason != 'snapshot_done' && reason != 'user_closed' && reason != 'streaming_disabled';
