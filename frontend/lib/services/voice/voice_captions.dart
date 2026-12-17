/// Live captions of a voice call: both speakers' words as they are said, like the captions of a video call.
///
/// The user's line grows from `transcript.partial` frames and is settled by `transcript.final`; PAI's line grows
/// from `assistant.text.delta` and is settled by `assistant.text.done` (or by `assistant.interrupted`, which keeps
/// only what was actually spoken). Newest last; only the last [maxLines] are kept.
library;

/// Who said a caption line.
enum VoiceSpeaker { user, assistant }

/// One caption line. [live] while it is still being said (a partial transcript or a streaming reply).
class VoiceCaption {
  final VoiceSpeaker speaker;
  final String id; // turn id (user) or response id (assistant)
  final String text;
  final bool live;
  final bool interrupted;

  const VoiceCaption({
    required this.speaker,
    required this.id,
    required this.text,
    this.live = false,
    this.interrupted = false,
  });

  VoiceCaption copyWith({String? text, bool? live, bool? interrupted}) => VoiceCaption(
    speaker: speaker,
    id: id,
    text: text ?? this.text,
    live: live ?? this.live,
    interrupted: interrupted ?? this.interrupted,
  );
}

/// The running caption list. Pure: the controller feeds it server events, the screens read [lines].
class VoiceCaptions {
  VoiceCaptions({this.maxLines = 40});

  final int maxLines;
  final List<VoiceCaption> _lines = [];
  final Set<String> _closedResponses = {}; // interrupted or done: late deltas for them are dropped

  List<VoiceCaption> get lines => List.unmodifiable(_lines);

  bool get isEmpty => _lines.isEmpty;

  /// The newest line, for a one-line preview (the floating call bubble).
  VoiceCaption? get latest => _lines.isEmpty ? null : _lines.last;

  int _indexOf(VoiceSpeaker speaker, String id) => _lines.lastIndexWhere((l) => l.speaker == speaker && l.id == id);

  void _put(VoiceCaption line) {
    final i = _indexOf(line.speaker, line.id);
    if (i >= 0) {
      _lines[i] = line;
    } else {
      _lines.add(line);
      if (_lines.length > maxLines) _lines.removeRange(0, _lines.length - maxLines);
    }
  }

  /// The user's words so far (replaces the previous partial of the same turn).
  void userPartial(String turnId, String text) {
    if (text.trim().isEmpty) return;
    final i = _indexOf(VoiceSpeaker.user, turnId);
    if (i >= 0 && !_lines[i].live) return; // already final
    _put(VoiceCaption(speaker: VoiceSpeaker.user, id: turnId, text: text.trim(), live: true));
  }

  /// What the server finally heard for this turn.
  void userFinal(String turnId, String text) {
    if (text.trim().isEmpty) {
      dropLiveUser(turnId);
      return;
    }
    _put(VoiceCaption(speaker: VoiceSpeaker.user, id: turnId, text: text.trim()));
  }

  /// A typed message inside the call.
  void userTyped(String text) =>
      _put(VoiceCaption(speaker: VoiceSpeaker.user, id: 'typed-${_lines.length}-${text.hashCode}', text: text));

  /// Removes unfinished user lines (speech that never became a request: noise, the assistant's own echo),
  /// all of them, or only [turnId]'s.
  void dropLiveUser([String? turnId]) =>
      _lines.removeWhere((l) => l.speaker == VoiceSpeaker.user && l.live && (turnId == null || l.id == turnId));

  void assistantDelta(String responseId, String delta) {
    if (delta.isEmpty || _closedResponses.contains(responseId)) return;
    final i = _indexOf(VoiceSpeaker.assistant, responseId);
    final text = i >= 0 ? _lines[i].text + delta : delta;
    _put(VoiceCaption(speaker: VoiceSpeaker.assistant, id: responseId, text: text, live: true));
  }

  void assistantDone(String responseId, String text) {
    _closedResponses.add(responseId);
    final i = _indexOf(VoiceSpeaker.assistant, responseId);
    final settled = text.isNotEmpty ? text : (i >= 0 ? _lines[i].text : '');
    if (settled.trim().isEmpty) {
      if (i >= 0) _lines.removeAt(i);
      return;
    }
    _put(VoiceCaption(speaker: VoiceSpeaker.assistant, id: responseId, text: settled));
  }

  /// The reply was cut off: keep only what was spoken (the server's `spoken_text`), marked as interrupted.
  void assistantInterrupted(String? responseId, String spokenText) {
    final i = responseId != null
        ? _indexOf(VoiceSpeaker.assistant, responseId)
        : _lines.lastIndexWhere((l) => l.speaker == VoiceSpeaker.assistant && l.live);
    if (responseId != null) _closedResponses.add(responseId);
    if (i < 0 || !_lines[i].live) return; // nothing streaming, or already settled
    _closedResponses.add(_lines[i].id);
    final text = spokenText.trim().isNotEmpty ? spokenText.trim() : _lines[i].text;
    if (text.trim().isEmpty) {
      _lines.removeAt(i);
      return;
    }
    _lines[i] = _lines[i].copyWith(text: text, live: false, interrupted: true);
  }

  void clear() {
    _lines.clear();
    _closedResponses.clear();
  }
}
