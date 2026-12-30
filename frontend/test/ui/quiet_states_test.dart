import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/device/device_connection_service.dart';
import 'package:pai_mobile/ui/shell/offline_banner.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';
import 'package:pai_mobile/ui/widgets/hud/hud.dart';

import 'golden_harness.dart';

/// The quiet empty, error and loading states and the "Can't reach your PAI server" banner, against the
/// StatesEmpty / StatesError / StatesLoading boards (phone versions too). The HUD look keeps its own states.
final _now = DateTime(2026, 11, 23, 14, 10);

Widget _shell(Widget body, {int tab = 0}) => PaiShell(
  index: tab,
  onSelect: (_) {},
  onSignOut: () {},
  onHelp: () {},
  animateBackground: false,
  destinations: [for (final x in PaiTab.values) x.destination],
  body: body,
);

class _Link {
  final state = ValueNotifier(DeviceConnectionState.connected);
  DateTime? last = DateTime(2026, 11, 23, 10, 42);
  int retries = 0;
}

Widget _banner(_Link link, Widget below) => Column(
  children: [
    QuietOfflineBanner(
      state: link.state,
      lastConnectedAt: () => link.last,
      onRetry: () async => link.retries++,
      grace: const Duration(milliseconds: 200),
    ),
    Expanded(child: below),
  ],
);

void main() {
  setUpAll(loadPaiFonts);

  final states = <String, Widget Function()>{
    'empty': () => HudEmptyState(
      icon: Icons.description_outlined,
      title: 'No notes yet',
      message: 'Write one here, or say “make a note of my parking spot” to PAI.',
      action: GlowButton(label: 'New note', onPressed: () {}),
    ),
    'error': () => HudErrorState(
      title: 'Could not load your notes',
      message: 'Check that this device can reach your PAI server, then try again.',
      details: 'SocketException: Connection refused (OS Error: Connection refused, errno = 111)',
      onRetry: () {},
    ),
    'loading': () => const HudSkeletonList(count: 4),
  };

  for (final MapEntry(key: name, value: build) in states.entries) {
    for (final mode in [ThemeMode.light, ThemeMode.dark]) {
      for (final (size, sizeName) in [(const Size(1280, 800), 'desktop'), (const Size(390, 844), 'phone')]) {
        testWidgets('$name state, $sizeName, ${mode.name}', (t) async {
          final link = _Link();
          await pumpHud(
            t,
            _shell(
              _banner(link, Material(type: MaterialType.transparency, child: build())),
              tab: PaiTab.notes.index,
            ),
            size: size,
            mode: mode,
            look: AppLook.quiet,
            now: _now,
          );
          if (name == 'error') {
            // The error board pairs a failed load with the offline banner.
            link.state.value = DeviceConnectionState.reconnecting;
            await t.pump(const Duration(milliseconds: 250));
            await t.tap(find.byKey(const Key('error-show-details')));
          }
          for (var i = 0; i < 3; i++) {
            await t.pump(const Duration(milliseconds: 100));
          }
          expect(t.takeException(), isNull);
          await expectGolden(t, 'quiet_state_${name}_${sizeName}_${mode.name}');
        });
      }
    }
  }

  testWidgets('the banner waits for the grace period, offers Retry and leaves when the link is back', (t) async {
    final link = _Link();
    await pumpHud(t, _shell(_banner(link, const SizedBox())), look: AppLook.quiet, now: _now);
    expect(find.byKey(const Key('offline-banner')), findsNothing);
    link.state.value = DeviceConnectionState.reconnecting;
    await t.pump(const Duration(milliseconds: 100));
    expect(find.byKey(const Key('offline-banner')), findsNothing); // a short blip shows nothing
    await t.pump(const Duration(milliseconds: 200));
    expect(find.byKey(const Key('offline-banner')), findsOneWidget);
    expect(find.textContaining('Using saved data from'), findsOneWidget);
    await t.tap(find.byKey(const Key('offline-retry')));
    await t.pump();
    expect(link.retries, 1);
    link.state.value = DeviceConnectionState.connected;
    await t.pump();
    expect(find.byKey(const Key('offline-banner')), findsNothing);
  });

  for (final look in AppLook.values) {
    testWidgets('a copy that was replaced says so and offers to take over (${look.name})', (t) async {
      final link = _Link();
      await pumpHud(t, _shell(_banner(link, const SizedBox())), look: look, now: _now);
      link.state.value = DeviceConnectionState.disconnected;
      link.state.value = DeviceConnectionState.replaced;
      await t.pump(const Duration(milliseconds: 250));
      expect(find.textContaining('PAI is open in another window'), findsOneWidget);
      expect(find.textContaining('Can’t reach your PAI server'), findsNothing);
      expect(find.text('Use here'), findsOneWidget);
      expect(t.takeException(), isNull);
      await t.tap(find.byKey(const Key('offline-retry')));
      await t.pump();
      expect(link.retries, 1);
      link.state.value = DeviceConnectionState.connected;
      await t.pump();
      expect(find.byKey(const Key('offline-banner')), findsNothing);
    });
  }

  testWidgets('no banner before the first connection, and none in the HUD look', (t) async {
    final link = _Link()..last = null;
    link.state.value = DeviceConnectionState.connecting;
    await pumpHud(t, _shell(_banner(link, const SizedBox())), look: AppLook.quiet, now: _now);
    await t.pump(const Duration(milliseconds: 400));
    expect(find.byKey(const Key('offline-banner')), findsNothing);

    final hud = _Link();
    await pumpHud(t, _shell(_banner(hud, const SizedBox())), look: AppLook.hud, now: _now);
    hud.state.value = DeviceConnectionState.disconnected;
    await t.pump(const Duration(milliseconds: 400));
    expect(find.byKey(const Key('offline-banner')), findsNothing);
  });

  testWidgets('the quiet error folds its details away until asked', (t) async {
    await pumpHud(
      t,
      _shell(Material(type: MaterialType.transparency, child: states['error']!())),
      look: AppLook.quiet,
      now: _now,
    );
    await t.pump();
    expect(find.byKey(const Key('error-details')), findsNothing);
    expect(find.text('Try again'), findsOneWidget);
    await t.tap(find.byKey(const Key('error-show-details')));
    await t.pump();
    expect(find.byKey(const Key('error-details')), findsOneWidget);
  });
}
