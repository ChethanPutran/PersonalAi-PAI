import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/services/voice/wake_word.dart';
import 'package:pai_mobile/ui/profile/wake_word_section.dart';
import 'package:shared_preferences/shared_preferences.dart';

class _FakeService implements WakeWordService {
  final requested = <String>[];
  @override
  ApiClient get api => throw UnimplementedError();
  @override
  Future<WakeWordCatalog> load() async => WakeWordCatalog(
    enabled: true,
    words: const [
      WakeWordInfo(id: 'alexa', label: 'Alexa', phrase: 'alexa'),
      WakeWordInfo(id: 'hey_jarvis', label: 'Hey Jarvis', phrase: 'hey jarvis'),
      WakeWordInfo(id: 'hey_nova', label: 'Hey Nova', phrase: 'hey nova', custom: true, formats: ['onnx']),
    ],
    requests: [for (final p in requested) WakeWordRequest(id: p, phrase: p, status: 'open')],
  );
  @override
  Future<WakeWordRequest> request(String phrase) async {
    requested.add(phrase);
    return WakeWordRequest(id: phrase, phrase: phrase, status: 'open');
  }
}

void main() {
  test('catalog parses builtin and custom words and own requests', () {
    final c = WakeWordCatalog.fromJson({
      'enabled': true,
      'words': [
        {'id': 'alexa', 'label': 'Alexa', 'phrase': 'alexa', 'kind': 'builtin'},
        {
          'id': 'hey_nova',
          'label': 'Hey Nova',
          'phrase': 'hey nova',
          'kind': 'custom',
          'formats': ['onnx'],
        },
      ],
      'requests': [
        {'id': 'r1', 'phrase': 'Hey Atlas', 'status': 'done', 'note': 'added'},
      ],
    });
    expect(c.words.map((w) => w.custom), [false, true]);
    expect(c.words[1].formats, ['onnx']);
    expect(c.requests.single.status, 'done');
    expect(const WakeWordCatalog().enabled, isFalse);
  });

  testWidgets('picking a word and switching on are remembered; asking for your own sends the phrase', (tester) async {
    SharedPreferences.setMockInitialValues({});
    final service = _FakeService();
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SingleChildScrollView(child: WakeWordSection(service: service)),
        ),
      ),
    );
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('wake-word')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Hey Jarvis').last);
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('wake-enabled')));
    await tester.pumpAndSettle();
    final saved = await WakeWordChoiceStore.load();
    expect(saved.wordId, 'hey_jarvis');
    expect(saved.enabled, isTrue);

    await tester.tap(find.byKey(const Key('wake-ask')));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const Key('wake-phrase')), 'Hey Atlas');
    await tester.tap(find.text('Send request'));
    await tester.pumpAndSettle();
    expect(service.requested, ['Hey Atlas']);
    expect(find.text('Waiting for an administrator to train it.'), findsOneWidget);
  });
}
