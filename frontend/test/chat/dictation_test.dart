import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/chat/dictation.dart';
import 'package:pai_mobile/ui/chat/chat_screen.dart';

import '../ui/fakes.dart';
import '../ui/golden_harness.dart';

class _FakeDictation implements Dictation {
  _FakeDictation({this.supported = true, this.allowed = true});
  @override
  final bool supported;
  final bool allowed;
  @override
  String? lastError;
  @override
  bool listening = false;
  void Function(String, bool)? onText;
  VoidCallback? onDone;

  @override
  Future<bool> init() async {
    if (!allowed) lastError = 'The microphone is not allowed for PAI. Turn it on in Settings.';
    return allowed;
  }

  @override
  Future<void> start({required void Function(String, bool) onText, required VoidCallback onDone}) async {
    listening = true;
    this.onText = onText;
    this.onDone = onDone;
  }

  @override
  Future<void> stop() async {
    listening = false;
  }
}

void main() {
  setUpAll(loadPaiFonts);

  Future<void> open(WidgetTester t, Dictation d) async {
    await pumpHud(t, ChatScreen(service: FakeChatService(), deviceId: 'dev', dictation: d));
    await t.pump(const Duration(milliseconds: 100));
  }

  String text(WidgetTester t) => t.widget<TextField>(find.byType(TextField)).controller!.text;

  testWidgets('spoken words follow what was typed and are not sent', (t) async {
    final d = _FakeDictation();
    await open(t, d);
    await t.enterText(find.byType(TextField), 'remind me');
    await t.tap(find.byKey(const Key('dictate')));
    await t.pump();
    expect(d.listening, isTrue);
    d.onText!('to call', false);
    await t.pump();
    expect(text(t), 'remind me to call');
    d.onText!('to call mom', true);
    d.onDone!();
    await t.pump();
    expect(text(t), 'remind me to call mom');
    expect(find.byTooltip('Dictate'), findsOneWidget);
    await t.pumpWidget(const SizedBox());
  });

  testWidgets('refused permission shows the reason and does not listen', (t) async {
    final d = _FakeDictation(allowed: false);
    await open(t, d);
    await t.tap(find.byKey(const Key('dictate')));
    await t.pump();
    await t.pump();
    expect(find.textContaining('microphone is not allowed'), findsOneWidget);
    expect(d.listening, isFalse);
    await t.pumpWidget(const SizedBox());
  });

  testWidgets('no mic button where dictation is unsupported', (t) async {
    await open(t, _FakeDictation(supported: false));
    expect(find.byKey(const Key('dictate')), findsNothing);
    await t.pumpWidget(const SizedBox());
  });
}
