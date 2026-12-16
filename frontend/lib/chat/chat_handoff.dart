import 'package:flutter/foundation.dart';

/// What Home asks the Assistant screen to do: send a request, or open an earlier conversation.
///
/// Home does not talk to the server. It puts the request here and switches to the Assistant tab, whose chat screen
/// does the work through its normal path, so planning, streaming, confirmations and the audit trail are the ones every
/// chat message already has. Both wait here while a reply is still being written.
class ChatHandoff extends ChangeNotifier {
  String? _prompt;
  String? _sessionId;

  /// True while a request is waiting to be sent.
  bool get hasPrompt => _prompt != null;

  /// True while a conversation is waiting to be opened.
  bool get hasSession => _sessionId != null;

  /// Queues [text] (trimmed); blank text is ignored. A newer request replaces one that has not been taken yet.
  void submit(String text) {
    final trimmed = text.trim();
    if (trimmed.isEmpty) return;
    _prompt = trimmed;
    notifyListeners();
  }

  /// Queues opening the conversation [id]. A newer one replaces one that has not been taken yet.
  void openSession(String id) {
    if (id.isEmpty) return;
    _sessionId = id;
    notifyListeners();
  }

  /// Returns the waiting request and clears it, or null when there is none.
  String? take() {
    final text = _prompt;
    _prompt = null;
    return text;
  }

  /// Returns the id of the conversation to open and clears it, or null when there is none.
  String? _attachDraft;

  /// Home's attach button: open the file browser in the Assistant, with [draft] (may be empty) placed in its box.
  void attach(String draft) {
    _attachDraft = draft.trim();
    notifyListeners();
  }

  String? _fill;

  /// Places [text] in the Assistant's box without sending it, for the user to finish (Documents' "Ask about it").
  void fill(String text) {
    if (text.trim().isEmpty) return;
    _fill = text;
    notifyListeners();
  }

  /// The text to place in the box, once (null when none is waiting).
  String? takeFill() {
    final t = _fill;
    _fill = null;
    return t;
  }

  /// The draft that came with an attach request, once (null when none is waiting).
  String? takeAttach() {
    final d = _attachDraft;
    _attachDraft = null;
    return d;
  }

  String? takeSession() {
    final id = _sessionId;
    _sessionId = null;
    return id;
  }
}
