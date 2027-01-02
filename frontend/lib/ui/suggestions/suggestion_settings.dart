import 'dart:async';

import 'package:flutter/material.dart';

import '../../suggestions/suggestion_api.dart';
import '../theme/theme.dart';

const _kinds = [
  ('job_failed', 'A watched job fails'),
  ('job_stuck', 'A watched job is stuck'),
  ('disk_full', 'A device’s disk is nearly full'),
  ('work_waiting', 'A device is back and work is waiting for it'),
];
const _levels = [('off', 'Nothing'), ('tell', 'Tell me'), ('suggest', 'Offer to act')];

/// "Suggestions" in Settings (PAI-AGT-008): how much PAI brings up about each kind, and quiet hours.
class SuggestionSettings extends StatefulWidget {
  const SuggestionSettings({super.key, required this.api});

  final SuggestionApi api;

  @override
  State<SuggestionSettings> createState() => _SuggestionSettingsState();
}

class _SuggestionSettingsState extends State<SuggestionSettings> {
  SuggestionLevels? _current;
  String? _note;

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  Future<void> _load() async {
    try {
      final levels = await widget.api.levels();
      if (!mounted) return;
      setState(() {
        _current = levels;
        _note = levels == null ? 'Suggestions are turned off on this server.' : null;
      });
    } catch (e) {
      if (mounted) setState(() => _note = 'Could not load your suggestion settings: $e');
    }
  }

  Future<void> _save(Map<String, dynamic> change) async {
    try {
      final saved = await widget.api.save(change);
      if (mounted) setState(() => _current = saved);
    } catch (e) {
      if (mounted) ScaffoldMessenger.maybeOf(context)?.showSnackBar(SnackBar(content: Text("Couldn't save: $e")));
    }
  }

  Widget _row(String label, String key, List<(String, String)> options, String value, ValueChanged<String> onChanged) =>
      Padding(
        padding: const EdgeInsets.symmetric(vertical: 4),
        child: Row(
          children: [
            Expanded(child: Text(label, style: const TextStyle(fontSize: 14))),
            const SizedBox(width: 8),
            DropdownButton<String>(
              key: Key(key),
              value: value,
              underline: const SizedBox.shrink(),
              items: [for (final (v, text) in options) DropdownMenuItem(value: v, child: Text(text))],
              onChanged: (v) {
                if (v != null && v != value) onChanged(v);
              },
            ),
          ],
        ),
      );

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    final c = _current;
    if (c == null) {
      return Padding(
        padding: const EdgeInsets.symmetric(vertical: 12),
        child: _note == null
            ? const Center(child: CircularProgressIndicator(strokeWidth: 2))
            : Text(_note!, style: TextStyle(fontSize: 14, color: p.muted)),
      );
    }
    final hours = [for (var h = 0; h < 24; h++) ('$h', '${h.toString().padLeft(2, '0')}:00')];
    final start = c.quietStart;
    return Material(
      type: MaterialType.transparency,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(
            'PAI never does anything without you, and an offer you take still asks before each change.',
            style: TextStyle(fontSize: 13, color: p.muted),
          ),
          const SizedBox(height: 8),
          for (final (kind, label) in _kinds)
            _row(
              label,
              'suggestion-$kind',
              _levels,
              c.levels[kind] ?? 'off',
              (v) => _save({
                'levels': {kind: v},
              }),
            ),
          const SizedBox(height: 8),
          Text('Quiet hours: no push, you still see it in PAI.', style: TextStyle(fontSize: 13, color: p.muted)),
          _row('From', 'quiet-from', [('', 'Never'), ...hours], start == null ? '' : '$start', (v) {
            unawaited(
              _save(
                v.isEmpty
                    ? {'clear_quiet_hours': true}
                    : {
                        'quiet_hours': {'start': int.parse(v), 'end': c.quietEnd ?? 7},
                      },
              ),
            );
          }),
          if (start != null)
            _row('Until', 'quiet-until', hours, '${c.quietEnd}', (v) {
              unawaited(
                _save({
                  'quiet_hours': {'start': start, 'end': int.parse(v)},
                }),
              );
            }),
        ],
      ),
    );
  }
}
