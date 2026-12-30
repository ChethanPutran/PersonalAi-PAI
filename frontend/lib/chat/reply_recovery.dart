import 'dart:async';

import '../models/chat.dart';

/// Finds the reply of a request whose stream went dead without closing (ISS-0496).
///
/// It only reads the saved chat: closing the stream would stop a request that still runs, and sending the message again
/// could run it twice. [start] when the stream falls silent, [stop] when it speaks again or the turn is over.
class ReplyRecovery {
  ReplyRecovery({required this.load, required this.text, required this.onReply, required this.onGiveUp});

  final Future<ChatSessionDetail> Function() load;
  final String text;
  final void Function(ChatMessage reply) onReply;
  final void Function() onGiveUp;

  static const pollEvery = Duration(seconds: 5);
  static const giveUpAfter = Duration(minutes: 15); // the server ends a request after 10 minutes
  static const _askTimeout = Duration(seconds: 15);

  Timer? _timer;
  bool _asking = false;
  int _round = 0; // a late answer to an earlier silence is ignored

  void start() {
    if (_timer != null) return;
    final round = ++_round;
    _timer = Timer.periodic(pollEvery, (t) {
      if (pollEvery * t.tick >= giveUpAfter) {
        stop();
        onGiveUp();
      } else {
        unawaited(_ask(round));
      }
    });
    unawaited(_ask(round));
  }

  void stop() {
    _timer?.cancel();
    _timer = null;
    _round++;
  }

  Future<void> _ask(int round) async {
    if (_asking) return;
    _asking = true;
    ChatMessage? reply;
    try {
      reply = storedReply((await load().timeout(_askTimeout)).messages, text);
    } catch (_) {
      // Still offline: the next round asks again.
    } finally {
      _asking = false;
    }
    if (reply == null || round != _round) return;
    stop();
    onReply(reply);
  }
}

/// The saved answer to the newest message with these words, or null while it has none.
ChatMessage? storedReply(List<ChatMessage> messages, String text) {
  final at = messages.lastIndexWhere((m) => m.role == 'user' && m.content.trim() == text.trim());
  if (at < 0 || at + 1 >= messages.length) return null;
  final next = messages[at + 1];
  return next.role == 'assistant' ? next : null;
}
