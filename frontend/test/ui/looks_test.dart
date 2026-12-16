// Both looks of the app (design PAI-FE-011): each theme carries its design, the quiet colours keep their contrast,
// and every main screen builds in both looks, dark and light, without a layout error or exception.
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/auth/auth_service.dart';
import 'package:pai_mobile/device/repositories/device_repository.dart';
import 'package:pai_mobile/home/home_overview.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/profile/settings_service.dart';
import 'package:pai_mobile/ui/auth/login_screen.dart';
import 'package:pai_mobile/ui/chat/chat_screen.dart';
import 'package:pai_mobile/ui/devices/devices_screen.dart';
import 'package:pai_mobile/ui/home/home_screen.dart';
import 'package:pai_mobile/ui/plugins/plugins_screen.dart';
import 'package:pai_mobile/ui/profile/profile_screen.dart';
import 'package:pai_mobile/ui/schedules/schedules_screen.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';
import 'package:pai_mobile/ui/tasks/tasks_screen.dart';
import 'package:pai_mobile/ui/theme/theme.dart';

import 'fakes.dart';
import 'golden_harness.dart';

class _Devices extends DeviceRepository {
  _Devices(this._list) : super(profileService: FakeProfileService());
  final List<DeviceInfo> _list;
  @override
  List<DeviceInfo> get devices => _list;
}

double _contrast(Color a, Color b) {
  final la = a.computeLuminance(), lb = b.computeLuminance();
  final hi = la > lb ? la : lb, lo = la > lb ? lb : la;
  return (hi + 0.05) / (lo + 0.05);
}

void main() {
  setUpAll(loadPaiFonts);

  group('themes', () {
    for (final look in [AppLook.quiet, AppLook.hud]) {
      for (final dark in [true, false]) {
        test('${look.name} ${dark ? 'dark' : 'light'} carries its design', () {
          final theme = dark ? PaiTheme.dark(look: look) : PaiTheme.light(look: look);
          final design = theme.extension<PaiDesign>();
          expect(design, isNotNull);
          expect(design!.look, look);
          expect(design.brightness, theme.brightness);
          expect(design.brackets, look == AppLook.hud, reason: 'corner brackets belong to the HUD look only');
        });
      }
    }

    test('the default and an unknown look are quiet', () {
      expect(PaiTheme.dark().extension<PaiDesign>()!.look, AppLook.quiet);
      expect(PaiTheme.light(look: AppLook.unknown).extension<PaiDesign>()!.look, AppLook.quiet);
    });

    test('quiet text colours keep WCAG AA on the surfaces they sit on', () {
      for (final dark in [true, false]) {
        final d = PaiDesign.quiet(dark ? Brightness.dark : Brightness.light);
        final p = PaiPalette.quiet(dark);
        for (final surface in [d.canvas, d.base, d.raised, d.overlay]) {
          for (final c in [p.strong, p.muted, p.faint, p.cyan, p.green, p.red, p.azure]) {
            expect(_contrast(c, surface), greaterThanOrEqualTo(4.5), reason: '$c on $surface (dark: $dark)');
          }
        }
        expect(_contrast(d.onAccent, d.accent), greaterThanOrEqualTo(4.5));
      }
    });
  });

  group('every main screen builds in both looks', () {
    final devices = [
      device('desk-linux', 'Desk Linux', 'linux'),
      device('pixel-8', 'Pixel 8', 'android', current: true),
      device('srv', 'Home server', 'linux', connected: false),
    ];
    HomeOverview overview() => HomeOverview(
      loadTasks: () async => sampleTasks(),
      loadSessions: () async => const [],
      loadSchedules: () async => sampleSchedules(),
      deviceRepository: _Devices(devices),
    );
    final screens = <String, Future<Widget> Function()>{
      'home': () async {
        final o = overview();
        addTearDown(o.dispose);
        await o.refresh();
        return HomeScreen(onSubmit: (_) {}, overview: o);
      },
      'devices': () async {
        final o = overview();
        addTearDown(o.dispose);
        await o.refresh();
        return DevicesScreen(repository: _Devices(devices), overview: o, onManage: () {});
      },
      'activity': () async => TasksScreen(service: FakeTaskService(sampleTasks())),
      'capabilities': () async => PluginsScreen(
        manager: FakePluginManager(),
        deviceRepository: FakeDeviceRepository(devices),
        thisDevice: devices[1],
      ),
      'settings': () async => ProfileScreen(
        service: FakeProfileService(),
        settings: SettingsService(initial: const {}),
        currentDeviceId: 'pixel-8',
        onLogout: () async {},
      ),
      'automations': () async => SchedulesScreen(
        service: FakeScheduleService(sampleSchedules()),
        taskService: FakeTaskService(const []),
        events: const Stream.empty(),
        profileService: FakeProfileService(),
        currentDeviceId: 'pixel-8',
      ),
      'login': () async => LoginScreen(
        auth: AuthService(baseUrl: 'http://backend.test'),
        onAuthenticated: () {},
      ),
      'assistant': () async => ChatScreen(service: FakeChatService(), deviceId: 'dev'),
    };
    for (final look in [AppLook.quiet, AppLook.hud]) {
      for (final mode in [ThemeMode.dark, ThemeMode.light]) {
        for (final entry in screens.entries) {
          testWidgets('${entry.key} (${look.name}, ${mode.name})', (t) async {
            final screen = await entry.value();
            await pumpHud(t, screen, look: look, mode: mode);
            for (var i = 0; i < 4; i++) {
              await t.pump(const Duration(milliseconds: 60));
            }
            expect(t.takeException(), isNull);
          });
        }
      }
    }
  });

  group('the shell in both looks', () {
    for (final look in [AppLook.quiet, AppLook.hud]) {
      for (final size in [phone, const Size(900, 700), const Size(1280, 800)]) {
        testWidgets('${look.name} at ${size.width.toInt()} px', (t) async {
          var selected = -1;
          await pumpHud(
            t,
            PaiShell(
              index: 0,
              onSelect: (i) => selected = i,
              onSignOut: () {},
              animateBackground: false,
              destinations: [for (final tab in PaiTab.values) tab.destination],
              body: const SizedBox.expand(),
            ),
            size: size,
            look: look,
          );
          await t.pump(const Duration(milliseconds: 200));
          expect(t.takeException(), isNull, reason: 'every destination fits (the sidebar scrolls)');
          if (size.width >= 720) {
            // The quiet sidebar draws line icons (PaiIcon), the HUD rail Material icons; the label is shown on
            // desktop, the tooltip on tablets.
            final devices = look == AppLook.hud
                ? find.byIcon(PaiTab.devices.icon)
                : (size.width >= 1100 ? find.text('Devices') : find.byTooltip('Devices'));
            await t.ensureVisible(devices.first);
            await t.pump();
            await t.tap(devices.first);
            expect(selected, PaiTab.devices.index);
          }
          expect(
            find.byKey(const Key('quiet-sidebar')),
            look == AppLook.quiet && size.width >= 720 ? findsOneWidget : findsNothing,
          );
        });
      }
    }
  });
}
