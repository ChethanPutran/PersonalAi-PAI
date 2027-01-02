import 'dart:async';

import 'package:flutter/material.dart';

import '../../learned/learned_api.dart';
import '../theme/theme.dart';

/// "Remember that “the web container” is web-1?" above the chat box (PAI-MEM-014). Nothing is stored until Remember.
/// Takes no room when there is nothing to ask.
class NameQuestions extends StatefulWidget {
  const NameQuestions({super.key, required this.api, this.reload});

  final LearnedApi api;

  /// The questions are read again when this changes.
  final Listenable? reload;

  @override
  State<NameQuestions> createState() => _NameQuestionsState();
}

class _NameQuestionsState extends State<NameQuestions> {
  List<({String id, String text})> _questions = const [];

  @override
  void initState() {
    super.initState();
    widget.reload?.addListener(_reload);
    unawaited(_load());
  }

  @override
  void dispose() {
    widget.reload?.removeListener(_reload);
    super.dispose();
  }

  void _reload() => unawaited(_load());

  Future<void> _load() async {
    final questions = await widget.api.proposals();
    if (mounted) setState(() => _questions = questions);
  }

  Future<void> _answer(String id, Future<void> Function(String) answer) async {
    try {
      await answer(id);
    } catch (e) {
      if (mounted) ScaffoldMessenger.maybeOf(context)?.showSnackBar(SnackBar(content: Text("Couldn't save that: $e")));
      return;
    }
    if (mounted)
      setState(
        () => _questions = [
          for (final q in _questions)
            if (q.id != id) q,
        ],
      );
  }

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        for (final q in _questions)
          Container(
            key: Key('name-${q.id}'),
            margin: const EdgeInsets.fromLTRB(12, 0, 12, 6),
            padding: const EdgeInsets.fromLTRB(12, 10, 12, 4),
            decoration: BoxDecoration(
              color: d.raised,
              borderRadius: BorderRadius.circular(10),
              border: Border.all(color: d.hairline),
            ),
            child: Row(
              children: [
                Expanded(child: Text(q.text, style: const TextStyle(fontSize: 14))),
                TextButton(
                  onPressed: () => unawaited(_answer(q.id, widget.api.remember)),
                  child: const Text('Remember'),
                ),
                TextButton(
                  onPressed: () => unawaited(_answer(q.id, widget.api.decline)),
                  child: Text('No', style: TextStyle(color: p.muted)),
                ),
              ],
            ),
          ),
      ],
    );
  }
}
