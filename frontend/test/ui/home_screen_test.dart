import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/ui/home/home_screen.dart';

import 'golden_harness.dart';

String _typed(WidgetTester t) => t.widget<TextField>(find.byKey(const Key('home-input'))).controller!.text;

void main() {
  setUpAll(loadPaiFonts);

  Future<List<String>> open(WidgetTester t, {Size size = phone}) async {
    final sent = <String>[];
    await pumpHud(t, HomeScreen(onSubmit: sent.add), size: size);
    return sent;
  }

  testWidgets('says what PAI is and asks what to do', (t) async {
    await open(t);
    expect(find.text('ALL YOU NEED IS ONE.'), findsOneWidget);
    expect(find.text('Just ask. PAI makes it happen.'), findsOneWidget);
    expect(find.text('What would you like me to do?'), findsOneWidget);
  });

  testWidgets('send hands the trimmed request over and clears the input', (t) async {
    final sent = await open(t);
    await t.enterText(find.byKey(const Key('home-input')), '  Run code on my server.  ');
    await t.tap(find.byKey(const Key('home-send')));
    await t.pump();
    expect(sent, ['Run code on my server.']);
    expect(_typed(t), isEmpty);
  });

  testWidgets('the keyboard send action does the same', (t) async {
    final sent = await open(t);
    await t.enterText(find.byKey(const Key('home-input')), 'Find something in my files.');
    await t.testTextInput.receiveAction(TextInputAction.send);
    await t.pump();
    expect(sent, ['Find something in my files.']);
  });

  testWidgets('blank input sends nothing', (t) async {
    final sent = await open(t);
    await t.enterText(find.byKey(const Key('home-input')), '   ');
    await t.tap(find.byKey(const Key('home-send')));
    await t.pump();
    expect(sent, isEmpty);
  });

  testWidgets('an example fills the input but is not sent', (t) async {
    final sent = await open(t);
    await t.tap(find.text('Build me a website.'));
    await t.pump();
    expect(_typed(t), 'Build me a website.');
    expect(sent, isEmpty);
  });

  testWidgets('every example from the product notes is offered', (t) async {
    await open(t);
    for (final example in kHomeExamples) {
      expect(find.text(example), findsOneWidget, reason: example);
    }
    expect(kHomeExamples, hasLength(6));
  });

  testWidgets('fits a small phone and a large desktop window without overflow', (t) async {
    await open(t, size: const Size(320, 640));
    expect(t.takeException(), isNull);
    await open(t, size: const Size(1600, 1000));
    expect(t.takeException(), isNull);
  });
}
