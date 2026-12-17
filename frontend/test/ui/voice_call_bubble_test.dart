import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/services/voice/voice_call.dart';
import 'package:pai_mobile/services/voice/voice_controller.dart';
import 'package:pai_mobile/services/voice/voice_events.dart';
import 'package:pai_mobile/services/voice/voice_socket.dart';
import 'package:pai_mobile/ui/theme/theme.dart';
import 'package:pai_mobile/ui/voice/voice_call_bubble.dart';
import 'package:pai_mobile/ui/voice/voice_screen.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../voice/fakes.dart';
import '../voice/voice_call_test.dart' show FakeCallBackground, ready;
import 'golden_harness.dart';

/// The voice call outlives its screen (PAI-FE-012): leaving the voice screen keeps the call behind a floating bubble
/// above every screen; tapping it returns, its cross ends the call. Both looks.

VoiceController _controller() => VoiceController(
  socket: VoiceSocket(factory: () async => FakeTransport()),
  mic: FakeMic(),
  player: FakePlayer(),
  pingEvery: const Duration(hours: 1),
);

final _nav = GlobalKey<NavigatorState>();

Future<void> _pumpApp(
  WidgetTester t,
  VoiceCall call, {
  AppLook look = AppLook.quiet,
  ThemeMode mode = ThemeMode.light,
}) async {
  PaiClock.now = () => testNow;
  addTearDown(() => PaiClock.now = DateTime.now);
  t.view.physicalSize = const Size(390, 844);
  t.view.devicePixelRatio = 1.0;
  addTearDown(t.view.reset);
  void open() => _nav.currentState!.push(
    MaterialPageRoute<void>(
      fullscreenDialog: true,
      builder: (_) => VoiceScreen(controller: call.controller ?? _controller(), call: call, deviceId: 'dev'),
    ),
  );
  await t.pumpWidget(
    MaterialApp(
      navigatorKey: _nav,
      debugShowCheckedModeBanner: false,
      theme: PaiTheme.light(look: look),
      darkTheme: PaiTheme.dark(look: look),
      themeMode: mode,
      builder: (context, child) => MediaQuery(
        data: MediaQuery.of(context).copyWith(disableAnimations: true),
        child: VoiceCallScope(
          call: call,
          child: VoiceCallBubbleLayer(call: call, onOpen: open, child: child!),
        ),
      ),
      home: Scaffold(
        appBar: AppBar(title: const Text('Chat')),
        body: ListView(
          padding: const EdgeInsets.all(16),
          children: [
            for (var i = 0; i < 6; i++)
              Padding(padding: const EdgeInsets.only(bottom: 12), child: Text('Earlier message ${i + 1}')),
            Builder(
              builder: (ctx) => TextButton(onPressed: open, child: const Text('Talk')),
            ),
          ],
        ),
      ),
    ),
  );
  await t.pump(const Duration(milliseconds: 100));
}

Future<void> _settle(WidgetTester t) async {
  for (var i = 0; i < 8; i++) {
    await t.pump(const Duration(milliseconds: 60));
  }
}

void main() {
  setUpAll(loadPaiFonts);
  setUp(() => SharedPreferences.setMockInitialValues({}));

  for (final (look, mode) in [
    (AppLook.quiet, ThemeMode.light),
    (AppLook.quiet, ThemeMode.dark),
    (AppLook.hud, ThemeMode.dark),
  ]) {
    testWidgets('leaving the voice screen keeps the call behind the bubble (${look.name}, ${mode.name})', (t) async {
      final bg = FakeCallBackground();
      final call = VoiceCall(background: bg, observeLifecycle: false);
      await _pumpApp(t, call, look: look, mode: mode);
      await t.tap(find.text('Talk'));
      await _settle(t);
      final c = call.controller!;
      c.handleEvent(ready);
      c.connection = VoiceConnection.connected;
      expect(find.byKey(const Key('voice-bubble')), findsNothing); // the screen shows the call itself
      c.handleEvent(const TranscriptFinal('t1', 'Remind me to call the bank at five'));
      c.handleEvent(const AssistantTextDelta('t1', 'r1', 'Done, I will remind you at 5 pm.'));
      c.handleEvent(const StateChanged(VoiceState.speaking));
      await _settle(t);

      // The HUD's chevron is a tooltip button, the quiet one a keyed button: both leave the call running.
      await t.tap(
        look == AppLook.hud ? find.byTooltip('Leave the call running') : find.byKey(const Key('voice-close')),
      );
      await _settle(t);
      expect(find.byType(VoiceScreen), findsNothing);
      expect(call.active, isTrue); // still talking
      expect(find.byKey(const Key('voice-bubble')), findsOneWidget);
      expect(find.byKey(const Key('voice-bubble-caption')), findsOneWidget);
      expect(t.takeException(), isNull);
      await expectGolden(t, 'voice_call_bubble_${look.name}_${mode.name}');

      // Tap the bubble: back to the same call.
      await t.tap(find.byKey(const Key('voice-bubble')));
      await _settle(t);
      expect(find.byType(VoiceScreen), findsOneWidget);
      expect(call.controller, same(c));
      expect(find.byKey(const Key('voice-bubble')), findsNothing);
      await t.runAsync(() => call.end().timeout(const Duration(seconds: 2)));
    });
  }

  testWidgets('the bubble\'s cross ends the call and the bubble goes away', (t) async {
    final bg = FakeCallBackground();
    final call = VoiceCall(background: bg, observeLifecycle: false);
    await _pumpApp(t, call);
    await t.tap(find.text('Talk'));
    await _settle(t);
    call.controller!.handleEvent(ready);
    await t.tap(find.byKey(const Key('voice-close')));
    await _settle(t);
    expect(find.byKey(const Key('voice-bubble')), findsOneWidget);
    await t.runAsync(() async {
      await t.tap(find.byKey(const Key('voice-bubble-end')));
      await Future<void>.delayed(const Duration(milliseconds: 50));
    });
    await _settle(t);
    expect(call.active, isFalse);
    expect(bg.calls, contains('stop'));
    expect(find.byKey(const Key('voice-bubble')), findsNothing);
  });

  testWidgets('End on the voice screen ends the call: no bubble afterwards', (t) async {
    final call = VoiceCall(background: FakeCallBackground(), observeLifecycle: false);
    await _pumpApp(t, call, look: AppLook.hud, mode: ThemeMode.dark);
    await t.tap(find.text('Talk'));
    await _settle(t);
    call.controller!.handleEvent(ready);
    await t.runAsync(() async {
      await t.tap(find.byIcon(Icons.call_end));
      await Future<void>.delayed(const Duration(milliseconds: 50));
    });
    await _settle(t);
    expect(call.active, isFalse);
    expect(find.byType(VoiceScreen), findsNothing);
    expect(find.byKey(const Key('voice-bubble')), findsNothing);
  });

  testWidgets('system back leaves the call running too', (t) async {
    final call = VoiceCall(background: FakeCallBackground(), observeLifecycle: false);
    await _pumpApp(t, call);
    await t.tap(find.text('Talk'));
    await _settle(t);
    call.controller!.handleEvent(ready);
    await _nav.currentState!.maybePop();
    await _settle(t);
    expect(find.byType(VoiceScreen), findsNothing);
    expect(call.active, isTrue);
    expect(find.byKey(const Key('voice-bubble')), findsOneWidget);
    // The layer over the app passes every touch outside the bubble through to the screen below.
    await t.tap(find.text('Talk'));
    await _settle(t);
    expect(find.byType(VoiceScreen), findsOneWidget);
    await t.runAsync(() => call.end().timeout(const Duration(seconds: 2)));
  });

  testWidgets('on Android the first leave asks once about the bubble over other apps', (t) async {
    final bg = FakeCallBackground()..overlaySupported = true;
    final call = VoiceCall(background: bg, observeLifecycle: false);
    await _pumpApp(t, call);
    await t.tap(find.text('Talk'));
    await _settle(t);
    call.controller!.handleEvent(ready);
    await t.tap(find.byKey(const Key('voice-close')));
    await _settle(t);
    expect(find.byKey(const Key('voice-overlay-ask')), findsOneWidget);
    await t.tap(find.text('Open settings'));
    await _settle(t);
    expect(bg.calls, contains('requestOverlay'));
    expect(find.byType(VoiceScreen), findsNothing);
    // Never again.
    await t.tap(find.byKey(const Key('voice-bubble')));
    await _settle(t);
    await t.tap(find.byKey(const Key('voice-close')));
    await _settle(t);
    expect(find.byKey(const Key('voice-overlay-ask')), findsNothing);
    expect(find.byType(VoiceScreen), findsNothing);
    await t.runAsync(() => call.end().timeout(const Duration(seconds: 2)));
  });
}
