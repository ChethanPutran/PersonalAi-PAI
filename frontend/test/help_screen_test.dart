import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/help/help_content.dart';
import 'package:pai_mobile/ui/help/help_screen.dart';

void main() {
  testWidgets('help lists every topic with its example', (t) async {
    t.view.physicalSize = const Size(800, 12000);
    t.view.devicePixelRatio = 1;
    addTearDown(t.view.reset);
    await t.pumpWidget(const MaterialApp(home: HelpScreen()));
    expect(find.text('What you can ask PAI'), findsOneWidget);
    for (final topic in kHelpTopics) {
      expect(find.text(topic.title), findsOneWidget, reason: topic.title);
      expect(find.text('"${topic.say}"'), findsOneWidget);
    }
    expect(find.text('Good to know'), findsOneWidget);
  });

  test('help content has no empty entries', () {
    for (final topic in kHelpTopics) {
      expect(topic.can, isNotEmpty);
      expect(topic.say, isNotEmpty);
    }
  });
}
