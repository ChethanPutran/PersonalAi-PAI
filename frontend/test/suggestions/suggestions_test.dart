// What PAI noticed, in the app (PAI-AGT-008): the offer cards above the chat box and the settings, in both looks.
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/suggestions/suggestion_api.dart';
import 'package:pai_mobile/ui/suggestions/suggestion_offers.dart';
import 'package:pai_mobile/ui/suggestions/suggestion_settings.dart';

import '../ui/golden_harness.dart';

class _Api extends SuggestionApi {
  _Api() : super(ApiClient(baseUrl: 'http://test'));

  List<Suggestion> open = const [
    Suggestion(id: 's1', title: 'nas: disk nearly full', requestText: 'Show what is using the space on nas.'),
  ];
  final dismissed = <String>[];
  final saved = <Map<String, dynamic>>[];

  @override
  Future<List<Suggestion>> offers() async => open;

  @override
  Future<void> dismiss(String id) async => dismissed.add(id);

  @override
  Future<SuggestionLevels?> levels() async => const SuggestionLevels(levels: {'disk_full': 'tell'});

  @override
  Future<SuggestionLevels> save(Map<String, dynamic> change) async {
    saved.add(change);
    return const SuggestionLevels(levels: {'disk_full': 'off'});
  }
}

void main() {
  for (final look in AppLook.values) {
    testWidgets('an offer shows what it will ask; Do it hands it over, Not now dismisses it (${look.name})', (t) async {
      final api = _Api();
      final taken = <String>[];
      var free = false;
      await pumpHud(
        t,
        Scaffold(
          body: SuggestionOffers(
            api: api,
            onAccept: (o) {
              if (free) taken.add(o.id);
              return free;
            },
          ),
        ),
        look: look,
      );
      await t.pump();
      expect(find.text('Show what is using the space on nas.'), findsOneWidget);
      await t.tap(find.text('Do it'));
      await t.pump();
      expect(find.byKey(const Key('offer-s1')), findsOneWidget, reason: 'the chat was busy');
      free = true;
      await t.tap(find.text('Do it'));
      await t.pump();
      expect(taken, ['s1']);
      expect(find.byKey(const Key('offer-s1')), findsNothing);
      expect(api.dismissed, isEmpty);
    });

    testWidgets('a level is saved for one kind (${look.name})', (t) async {
      final api = _Api();
      await pumpHud(
        t,
        Scaffold(
          body: ListView(children: [SuggestionSettings(api: api)]),
        ),
        look: look,
      );
      await t.pump();
      await t.tap(find.byKey(const Key('suggestion-disk_full')));
      await t.pump(const Duration(seconds: 1));
      await t.tap(find.text('Nothing').last);
      await t.pump(const Duration(seconds: 1));
      expect(api.saved, [
        {
          'levels': {'disk_full': 'off'},
        },
      ]);
    });
  }
}
