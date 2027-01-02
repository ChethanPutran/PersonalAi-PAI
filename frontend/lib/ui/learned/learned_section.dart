import 'dart:async';

import 'package:flutter/material.dart';

import '../../learned/learned_api.dart';
import '../theme/theme.dart';
import '../widgets/confirm_dialog.dart';

/// "What PAI has learned" in Settings (PAI-MEM-014): each entry can be forgotten, or all of them.
class LearnedSection extends StatefulWidget {
  const LearnedSection({super.key, required this.api});

  final LearnedApi api;

  @override
  State<LearnedSection> createState() => _LearnedSectionState();
}

class _LearnedSectionState extends State<LearnedSection> {
  List<LearnedItem>? _items;
  String? _error;

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  Future<void> _load() async {
    try {
      final items = await widget.api.list();
      if (mounted) {
        setState(() {
          _items = items;
          _error = null;
        });
      }
    } catch (e) {
      if (mounted) setState(() => _error = 'Could not load what PAI has learned: $e');
    }
  }

  Future<void> _change(Future<void> Function() request) async {
    try {
      await request();
    } catch (e) {
      if (mounted) ScaffoldMessenger.maybeOf(context)?.showSnackBar(SnackBar(content: Text("Couldn't forget: $e")));
      return;
    }
    await _load();
  }

  Future<void> _forgetAll() async {
    final sure = await confirmDestructive(
      context,
      title: 'Forget everything PAI has learned?',
      message: 'It cannot be brought back.',
      confirmLabel: 'Forget all',
    );
    if (sure) await _change(widget.api.forgetAll);
  }

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    final items = _items;
    final muted = TextStyle(fontSize: 14, color: p.muted);
    if (items == null) {
      return Padding(
        padding: const EdgeInsets.symmetric(vertical: 12),
        child: _error == null
            ? const Center(child: CircularProgressIndicator(strokeWidth: 2))
            : Text(_error!, style: muted),
      );
    }
    return Material(
      type: MaterialType.transparency,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text('Notes from requests that went wrong and then worked, so that the next one is right.', style: muted),
          const SizedBox(height: 8),
          if (items.isEmpty) Text('Nothing learned yet.', style: muted),
          for (final item in items)
            Padding(
              key: Key('learned-${item.id}'),
              padding: const EdgeInsets.symmetric(vertical: 4),
              child: Row(
                children: [
                  Expanded(child: Text(item.text, style: const TextStyle(fontSize: 14))),
                  TextButton(
                    onPressed: () => unawaited(_change(() => widget.api.forget(item))),
                    child: const Text('Forget'),
                  ),
                ],
              ),
            ),
          if (items.isNotEmpty)
            Align(
              alignment: Alignment.centerRight,
              child: TextButton(onPressed: () => unawaited(_forgetAll()), child: const Text('Forget all')),
            ),
        ],
      ),
    );
  }
}
