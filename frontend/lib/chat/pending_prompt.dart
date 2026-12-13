import 'package:flutter/foundation.dart';

/// A request typed on Home that the Assistant screen has not sent yet.
///
/// Home does not talk to the server. It puts the text here and switches to the Assistant tab, whose chat screen
/// sends it through its normal path, so planning, streaming, confirmations and the audit trail are the ones every chat
/// message already has. The text waits here while a reply is still being written.
class PendingPrompt extends ChangeNotifier {
  String? _text;

  /// True while a request is waiting to be sent.
  bool get hasPrompt => _text != null;

  /// Queues [text] (trimmed); blank text is ignored. A newer request replaces one that has not been taken yet.
  void submit(String text) {
    final trimmed = text.trim();
    if (trimmed.isEmpty) return;
    _text = trimmed;
    notifyListeners();
  }

  /// Returns the waiting request and clears it, or null when there is none.
  String? take() {
    final text = _text;
    _text = null;
    return text;
  }
}
