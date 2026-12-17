import 'package:flutter/material.dart';

import '../../models/chat.dart';
import '../theme/theme.dart';

/// What the chat shows about the rolling session summary (PAI-MEM-008 "UI status"): while older messages are folded
/// into the summary a quiet "Compacting earlier messages…" row, then a divider where the summarized part ends.
///
/// Fed by the session detail's `context` (after a load or reload) and by `chat.compaction` steps from the chat status
/// stream. Holds counts only: the summary text never reaches the app.
class ChatCompactionTracker extends ChangeNotifier {
  bool _running = false;
  bool _failed = false;
  int _summarized = 0;
  int _historyWindow = 10;

  /// A fold is running now.
  bool get running => _running;

  /// The newest fold could not be saved (model failure or refused by the guard).
  bool get failed => _failed;

  /// How many of the oldest messages the summary covers.
  int get summarizedMessages => _summarized;

  /// How many newest messages every prompt carries word for word.
  int get historyWindow => _historyWindow;

  /// The state read back with the session (null = the server does not report it: show nothing).
  void applyContext(ChatContextState? context) {
    _running = context?.compacting ?? false;
    _summarized = context?.summarizedMessages ?? 0;
    _historyWindow = context?.historyWindow ?? 10;
    final last = context?.lastPhase;
    _failed = !_running && (last == CompactionPhase.failed || last == CompactionPhase.rejected);
    notifyListeners();
  }

  /// One step pushed while the chat is open.
  void apply(ChatCompaction step) {
    switch (step.phase) {
      case CompactionPhase.started:
        _running = true;
        _failed = false;
      case CompactionPhase.folded:
        _running = false;
        _failed = false;
        _summarized = step.summarizedMessages;
      case CompactionPhase.failed || CompactionPhase.rejected:
        _running = false;
        _failed = true;
      case CompactionPhase.skipped:
        _running = false;
    }
    notifyListeners();
  }

  /// A different chat is shown (or a new one started).
  void reset() => applyContext(null);
}

/// The plain explanation behind the divider (the web chat says the same).
String _explainer(int window) => 'PAI keeps the last $window messages word for word and a short summary of the rest.';

/// The row at the end of the conversation while a fold runs, or after one failed. Nothing otherwise.
class ChatCompactionStatusRow extends StatelessWidget {
  const ChatCompactionStatusRow({super.key, required this.tracker});
  final ChatCompactionTracker tracker;

  @override
  Widget build(BuildContext context) {
    if (tracker.running) return const _RunningRow();
    if (tracker.failed) return const _FailedRow();
    return const SizedBox.shrink();
  }
}

class _RunningRow extends StatelessWidget {
  const _RunningRow();

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    final d = context.design;
    final animate = PaiMotion.of(context);
    return Semantics(
      liveRegion: true,
      child: Padding(
        key: const Key('chat-compaction-running'),
        padding: const EdgeInsets.symmetric(vertical: 4),
        child: Row(
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            SizedBox(
              width: 12,
              height: 12,
              child: animate
                  ? CircularProgressIndicator(strokeWidth: 1.5, color: p.muted)
                  // Reduced motion (and goldens): a still ring instead of a spinner.
                  : DecoratedBox(
                      decoration: BoxDecoration(
                        shape: BoxShape.circle,
                        border: Border.all(color: p.muted, width: 1.5),
                      ),
                    ),
            ),
            const SizedBox(width: 8),
            Flexible(
              child: Text(
                d.label('Compacting earlier messages…'),
                style: TextStyle(fontSize: 12, fontWeight: FontWeight.w500, color: p.muted),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _FailedRow extends StatelessWidget {
  const _FailedRow();

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    return Padding(
      key: const Key('chat-compaction-failed'),
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Text(
        context.design.label("Couldn't summarize earlier messages; older ones are kept out of context"),
        textAlign: TextAlign.center,
        style: TextStyle(fontSize: 12, color: p.faint),
      ),
    );
  }
}

/// A hairline divider above the first message the model still reads word for word: "Earlier messages summarized ·
/// N messages". Tap it for what that means.
class ChatCompactionDivider extends StatefulWidget {
  const ChatCompactionDivider({super.key, required this.summarized, this.historyWindow = 10});
  final int summarized;
  final int historyWindow;

  @override
  State<ChatCompactionDivider> createState() => _ChatCompactionDividerState();
}

class _ChatCompactionDividerState extends State<ChatCompactionDivider> {
  bool _open = false;

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    final d = context.design;
    final n = widget.summarized;
    final label = d.label('Earlier messages summarized · $n ${n == 1 ? 'message' : 'messages'}');
    final line = Expanded(child: Container(height: 1, color: d.hairline));
    return Column(
      key: const Key('chat-compaction-divider'),
      mainAxisSize: MainAxisSize.min,
      children: [
        Semantics(
          button: true,
          expanded: _open,
          child: InkWell(
            borderRadius: BorderRadius.circular(6),
            onTap: () => setState(() => _open = !_open),
            child: Padding(
              padding: const EdgeInsets.symmetric(vertical: 6),
              child: Row(
                children: [
                  line,
                  const SizedBox(width: 10),
                  Flexible(
                    flex: 0,
                    child: Text(
                      label,
                      style: TextStyle(fontSize: 12, fontWeight: FontWeight.w500, color: p.faint),
                    ),
                  ),
                  const SizedBox(width: 4),
                  Icon(Icons.info_outline, size: 13, color: p.faint),
                  const SizedBox(width: 10),
                  line,
                ],
              ),
            ),
          ),
        ),
        if (_open)
          Padding(
            padding: const EdgeInsets.only(top: 2, bottom: 4),
            child: Text(
              _explainer(widget.historyWindow),
              key: const Key('chat-compaction-explainer'),
              textAlign: TextAlign.center,
              style: TextStyle(fontSize: 12, color: p.muted),
            ),
          ),
      ],
    );
  }
}
