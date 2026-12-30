import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/chat/chat_status_service.dart';
import 'package:pai_mobile/chat/chat_stream.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/models/chat.dart';
import 'package:pai_mobile/ui/chat/chat_screen.dart';
import 'package:pai_mobile/ui/widgets/hud/hud.dart';

import '../ui/fakes.dart';
import '../ui/golden_harness.dart';

/// Copy and Edit under chat messages (ISS-0499, ISS-0507).
class _Status extends ChatStatusService {
  _Status(ApiClient api, String sid) : super(api: api, sessionId: sid);
  @override
  Future<void> connect() async {}
  @override
  Future<bool> waitUntilConnected({Duration timeout = const Duration(seconds: 2)}) async => true;
}

Future<void> _pumpFor(WidgetTester t) async {
  for (var i = 0; i < 6; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

void main() {
  setUpAll(loadPaiFonts);
  setUp(() => HudBackground.debugFlat = true);
  tearDown(() => HudBackground.debugFlat = false);

  for (final (look, size) in [
    (AppLook.quiet, const Size(1280, 800)),
    (AppLook.quiet, const Size(390, 844)),
    (AppLook.hud, const Size(390, 844)),
  ]) {
    testWidgets('a message can be copied and a sent one edited, ${look.name} at ${size.width.toInt()} px', (t) async {
      String? copied;
      t.binding.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, (call) async {
        if (call.method == 'Clipboard.setData') copied = (call.arguments as Map)['text'] as String;
        return null;
      });
      addTearDown(() => t.binding.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, null));
      final chat = FakeChatService();
      await pumpHud(
        t,
        ChatScreen(service: chat, deviceId: 'dev', statusServiceFactory: (api, sid) => _Status(api, sid)),
        size: size,
        look: look,
      );
      await _pumpFor(t);
      final input = find.byType(TextField).last;
      await t.enterText(input, 'Find the largest logs');
      await t.tap(find.byTooltip('Send'));
      await _pumpFor(t);
      chat.stream.add(const ChatStreamDelta('Found **three**'));
      await _pumpFor(t);
      expect(find.byKey(const Key('message-copy')), findsOneWidget, reason: 'not on a reply still being written');

      chat.stream.add(
        ChatStreamDone(ChatResponse(message: 'Found **three**', status: 'completed', sessionId: 's1', tasks: const [])),
      );
      unawaited(chat.stream.close());
      await _pumpFor(t);
      expect(find.byKey(const Key('message-copy')), findsNWidgets(2));
      expect(find.byKey(const Key('message-edit')), findsOneWidget, reason: "only on the user's own message");

      await t.tap(find.byKey(const Key('message-copy')).last);
      await t.pump();
      expect(copied, 'Found **three**');
      expect(find.byTooltip('Copied'), findsOneWidget);
      await t.pump(const Duration(seconds: 3));
      expect(find.byTooltip('Copied'), findsNothing);

      await t.enterText(input, 'draft');
      await t.tap(find.byKey(const Key('message-edit')));
      await _pumpFor(t);
      expect(t.widget<TextField>(input).controller!.text, 'Find the largest logs');
      expect(find.byKey(const Key('editing-bar')), findsOneWidget);
      await t.tap(find.byKey(const Key('editing-cancel')));
      await _pumpFor(t);
      expect(t.widget<TextField>(input).controller!.text, 'draft', reason: 'cancelling gives the draft back');
      expect(find.byKey(const Key('editing-bar')), findsNothing);
      expect(find.byKey(const Key('message-edit')), findsOneWidget, reason: 'nothing was sent');
      expect(t.takeException(), isNull);
    });
  }
}
