import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/home/starter_goals.dart';

void main() {
  test('every plugin a starter goal needs exists, and has a display name', () {
    const builtin = {'agent', 'web_search', 'notes', 'maps', 'documents'};
    final registry = Directory('../plugin_registry/plugins');
    expect(registry.existsSync(), isTrue, reason: 'run from frontend/ in a full checkout');
    final known = {
      ...builtin,
      for (final entry in registry.listSync())
        if (entry is Directory) entry.uri.pathSegments.where((s) => s.isNotEmpty).last,
    };
    for (final goal in kStarterGoals) {
      for (final id in goal.needs) {
        expect(known, contains(id), reason: '"${goal.text}" needs unknown plugin $id');
        expect(kStarterPluginNames, contains(id), reason: 'no display name for $id');
      }
    }
  });

  test('goals are complete sentences, unique, and at least one works for everyone', () {
    final texts = kStarterGoals.map((g) => g.text).toList();
    expect(texts.toSet().length, texts.length);
    expect(texts.every((t) => t.trim().length > 10), isTrue);
    expect(kStarterGoals.any((g) => g.needs.isEmpty), isTrue);
  });

  test('splitting separates what can run now from what is missing a plugin, naming what is missing', () {
    const goals = [
      StarterGoal('works for all'),
      StarterGoal('needs maps', needs: ['maps']),
      StarterGoal('needs both', needs: ['maps', 'notes']),
    ];
    final split = splitStarters(goals, (id) => id == 'maps');
    expect(split.ready.map((g) => g.text), ['works for all', 'needs maps']);
    expect(split.locked.single.$1.text, 'needs both');
    expect(split.locked.single.$2, ['Notes']);
    expect(splitStarters(goals, (_) => true).locked, isEmpty);
    expect(splitStarters(goals, (_) => false).ready.map((g) => g.text), ['works for all']);
  });
}
