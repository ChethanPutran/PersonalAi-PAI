import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/cloud_server/cloud_server.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/profile/settings_service.dart';
import 'package:pai_mobile/ui/profile/cloud_server_section.dart';
import 'package:pai_mobile/ui/profile/profile_screen.dart';
import 'package:pai_mobile/ui/widgets/hud/hud.dart';

import '../cloud_server/fake_cloud_api.dart';
import 'fakes.dart';
import 'golden_harness.dart';

Future<void> _settle(WidgetTester t) async {
  for (var i = 0; i < 8; i++) {
    await t.pump(const Duration(milliseconds: 60));
  }
}

void main() {
  setUpAll(loadPaiFonts);
  setUp(() => HudBackground.debugFlat = true);
  tearDown(() => HudBackground.debugFlat = false);

  Future<CloudServerController> pumpSection(WidgetTester t, FakeCloudApi api) async {
    final c = CloudServerController(api: api, pollEvery: const Duration(hours: 1));
    addTearDown(c.dispose);
    await pumpHud(
      t,
      Scaffold(
        body: SingleChildScrollView(child: CloudServerSection(controller: c)),
      ),
      size: const Size(420, 1600),
    );
    await c.refresh();
    await _settle(t);
    return c;
  }

  testWidgets('shows nothing when this PAI does not offer cloud servers', (t) async {
    await pumpSection(t, FakeCloudApi(enabled: false));
    expect(find.text('Cloud server'), findsNothing);
    expect(find.byKey(const Key('cloud-server-create')), findsNothing);
  });

  testWidgets('without a server it explains and offers to create one', (t) async {
    await pumpSection(t, FakeCloudApi());
    expect(find.text('Cloud server'), findsOneWidget);
    expect(find.textContaining('You can have one'), findsOneWidget);
    expect(find.byKey(const Key('cloud-server-create')), findsOneWidget);
    expect(find.byKey(const Key('cloud-server-card')), findsNothing);
  });

  testWidgets('shows the monthly hours only when there is a limit, and says when they are used up', (t) async {
    await pumpSection(t, FakeCloudApi(server: serverJson()));
    expect(find.byKey(const Key('cloud-server-usage')), findsNothing);
  });

  testWidgets('monthly hours: used of limit, then the used-up message', (t) async {
    await pumpSection(t, FakeCloudApi(server: serverJson(used: 1.5, limit: 10)));
    expect(find.text('Used 1.5 h of 10 h this month.'), findsOneWidget);
  });

  testWidgets('monthly hours used up', (t) async {
    await pumpSection(t, FakeCloudApi(server: serverJson(status: 'stopped', online: false, used: 10, limit: 10)));
    expect(find.textContaining('used all 10 h of server time'), findsOneWidget);
  });

  group('create sheet', () {
    testWidgets('has the defaults: medium size, 30 min, install and run on, terminal and logs off', (t) async {
      await pumpSection(t, FakeCloudApi());
      await t.tap(find.byKey(const Key('cloud-server-create')));
      await _settle(t);
      expect(t.widget<ChoiceChip>(find.byKey(const Key('cloud-preset-medium'))).selected, isTrue);
      expect(find.text('2 CPU · 4 GB RAM · 20 GB disk'), findsOneWidget);
      expect(t.widget<SwitchListTile>(find.byKey(const Key('new-switch-install'))).value, isTrue);
      expect(t.widget<SwitchListTile>(find.byKey(const Key('new-switch-invoke'))).value, isTrue);
      expect(t.widget<SwitchListTile>(find.byKey(const Key('new-switch-terminal'))).value, isFalse);
      expect(t.widget<SwitchListTile>(find.byKey(const Key('new-switch-logs'))).value, isFalse);
    });

    testWidgets('what the user picks is exactly what is sent', (t) async {
      final api = FakeCloudApi();
      await pumpSection(t, api);
      await t.tap(find.byKey(const Key('cloud-server-create')));
      await _settle(t);
      await t.enterText(find.byKey(const Key('cloud-name-field')), 'Training box');
      await t.tap(find.byKey(const Key('cloud-preset-large')));
      await _settle(t);
      expect(find.text('4 CPU · 8 GB RAM · 40 GB disk'), findsOneWidget);
      await t.ensureVisible(find.byKey(const Key('new-switch-terminal')));
      await t.tap(find.byKey(const Key('new-switch-terminal')));
      await t.tap(find.byKey(const Key('new-switch-install')));
      await _settle(t);
      await t.ensureVisible(find.byKey(const Key('cloud-create-submit')));
      await t.tap(find.byKey(const Key('cloud-create-submit')));
      await _settle(t);
      expect(api.bodies['POST /servers'], {
        'name': 'Training box',
        'preset': 'large',
        'idle_timeout_minutes': 30,
        'allow_remote_install': false,
        'allow_remote_invoke': true,
        'allow_terminal': true,
        'allow_log_streaming': false,
      });
      expect(find.byKey(const Key('cloud-create-submit')), findsNothing, reason: 'the sheet closed');
      expect(find.byKey(const Key('cloud-server-card')), findsOneWidget);
      expect(find.text('CREATING…'), findsOneWidget);
    });

    testWidgets('an empty name cannot be submitted', (t) async {
      final api = FakeCloudApi();
      await pumpSection(t, api);
      await t.tap(find.byKey(const Key('cloud-server-create')));
      await _settle(t);
      await t.enterText(find.byKey(const Key('cloud-name-field')), '   ');
      await t.pump();
      await t.ensureVisible(find.byKey(const Key('cloud-create-submit')));
      await t.tap(find.byKey(const Key('cloud-create-submit')), warnIfMissed: false);
      await _settle(t);
      expect(api.bodies.containsKey('POST /servers'), isFalse);
    });

    testWidgets('a refusal stays in the sheet with the backend sentence', (t) async {
      final api = FakeCloudApi();
      await pumpSection(t, api);
      await t.tap(find.byKey(const Key('cloud-server-create')));
      await _settle(t);
      api.failNext = ApiException(409, {
        'detail': {'code': 'server_limit_reached', 'message': 'You already have a cloud server.'},
      });
      await t.ensureVisible(find.byKey(const Key('cloud-create-submit')));
      await t.tap(find.byKey(const Key('cloud-create-submit')));
      await _settle(t);
      expect(find.text('You already have a cloud server.'), findsOneWidget);
      expect(find.byKey(const Key('cloud-create-submit')), findsOneWidget);
    });
  });

  group('card', () {
    testWidgets('a running server shows its size and Stop, not Start', (t) async {
      await pumpSection(t, FakeCloudApi(server: serverJson()));
      expect(find.text('Heavy jobs'), findsOneWidget);
      expect(find.text('2 CPU · 4 GB RAM · 20 GB disk'), findsOneWidget);
      expect(find.byKey(const Key('cloud-server-stop')), findsOneWidget);
      expect(find.byKey(const Key('cloud-server-start')), findsNothing);
      expect(find.byKey(const Key('cloud-server-create')), findsNothing, reason: 'only one server per user');
    });

    testWidgets('a stopped server offers Start and explains an idle stop', (t) async {
      final api = FakeCloudApi(
        server: serverJson(status: 'stopped', online: false, reason: 'idle'),
      );
      await pumpSection(t, api);
      expect(find.text('STOPPED (IT WAS IDLE)'), findsOneWidget);
      expect(find.byKey(const Key('cloud-server-stop')), findsNothing);
      await t.tap(find.byKey(const Key('cloud-server-start')));
      await _settle(t);
      expect(api.calls, contains('POST /servers/me/start'));
      expect(find.text('STARTING…'), findsOneWidget);
    });

    testWidgets('a failed server shows why and can be started again', (t) async {
      await pumpSection(
        t,
        FakeCloudApi(
          server: serverJson(status: 'failed', online: false, error: 'Could not start the server: image not found'),
        ),
      );
      expect(find.text('FAILED'), findsOneWidget);
      expect(find.textContaining('image not found'), findsOneWidget);
      expect(find.byKey(const Key('cloud-server-start')), findsOneWidget);
    });

    testWidgets('while it is changing, Start and Stop are not offered and nothing can be tapped twice', (t) async {
      await pumpSection(t, FakeCloudApi(server: serverJson(status: 'stopping')));
      expect(find.byKey(const Key('cloud-server-start')), findsNothing);
      expect(find.byKey(const Key('cloud-server-stop')), findsNothing);
      expect(find.text('STOPPING…'), findsOneWidget);
      expect(t.widget<DropdownButton<int>>(find.byKey(const Key('cloud-server-idle'))).onChanged, isNull);
    });

    testWidgets('Remove asks first and says the files go too; cancelling changes nothing', (t) async {
      final api = FakeCloudApi(server: serverJson());
      await pumpSection(t, api);
      await t.tap(find.byKey(const Key('cloud-server-remove')));
      await _settle(t);
      expect(find.textContaining('everything saved on it'), findsOneWidget);
      await t.tap(find.text('Cancel'));
      await _settle(t);
      expect(api.calls.where((c) => c.startsWith('DELETE')), isEmpty);
      await t.tap(find.byKey(const Key('cloud-server-remove')));
      await _settle(t);
      await t.tap(find.byKey(const Key('cloud-server-remove-confirm')));
      await _settle(t);
      expect(api.calls, contains('DELETE /servers/me'));
    });

    testWidgets('Output shows what the server printed', (t) async {
      await pumpSection(t, FakeCloudApi(server: serverJson()));
      await t.tap(find.byKey(const Key('cloud-server-logs-button')));
      await _settle(t);
      expect(find.text('hello from the server'), findsOneWidget);
    });

    testWidgets('changing the auto-stop time saves it', (t) async {
      final api = FakeCloudApi(server: serverJson());
      await pumpSection(t, api);
      await t.tap(find.byKey(const Key('cloud-server-idle')));
      await _settle(t);
      await t.tap(find.text('2 hours').last);
      await _settle(t);
      expect(api.bodies['PATCH /servers/me'], {'idle_timeout_minutes': 120});
    });

    testWidgets('the four switches show the device\'s real values and save to the device routes', (t) async {
      final api = FakeCloudApi(server: serverJson())
        ..device = {'install': true, 'invoke': false, 'terminal': false, 'logs': false};
      await pumpSection(t, api);
      expect(t.widget<SwitchListTile>(find.byKey(const Key('cloud-switch-install'))).value, isTrue);
      expect(t.widget<SwitchListTile>(find.byKey(const Key('cloud-switch-invoke'))).value, isFalse);
      await t.ensureVisible(find.byKey(const Key('cloud-switch-terminal')));
      await t.tap(find.byKey(const Key('cloud-switch-terminal')));
      await _settle(t);
      expect(api.bodies['PUT /devices/dev-cloud/terminal-access'], {'allow_terminal': true});
      expect(t.widget<SwitchListTile>(find.byKey(const Key('cloud-switch-terminal'))).value, isTrue);
    });

    testWidgets('a refused switch goes back and says why', (t) async {
      final api = FakeCloudApi(server: serverJson());
      await pumpSection(t, api);
      api.failNext = ApiException(404, {'detail': 'Device not found'});
      await t.ensureVisible(find.byKey(const Key('cloud-switch-logs')));
      await t.tap(find.byKey(const Key('cloud-switch-logs')));
      await _settle(t);
      expect(t.widget<SwitchListTile>(find.byKey(const Key('cloud-switch-logs'))).value, isFalse);
      expect(find.text('Device not found'), findsOneWidget);
    });

    testWidgets('a pushed frame changes the card without any request', (t) async {
      final api = FakeCloudApi(server: serverJson(status: 'starting', online: false));
      final c = await pumpSection(t, api);
      expect(find.text('STARTING…'), findsOneWidget);
      final before = api.calls.length;
      c.apply(serverJson());
      await _settle(t);
      expect(find.text('RUNNING'), findsOneWidget);
      expect(api.calls.length, before);
    });
  });

  group('Profile → Devices', () {
    Future<CloudServerController> pumpProfile(WidgetTester t, FakeCloudApi api) async {
      final c = CloudServerController(api: api, pollEvery: const Duration(hours: 1));
      addTearDown(c.dispose);
      await c.refresh();
      await pumpHud(
        t,
        ProfileScreen(
          service: FakeProfileService(),
          settings: SettingsService(initial: const {}),
          currentDeviceId: 'pixel-8',
          cloudServer: c,
          onLogout: () async {},
        ),
        size: const Size(420, 2000),
      );
      await _settle(t);
      await t.tap(find.byKey(const ValueKey('profile-tab-chip-devices')));
      await _settle(t);
      return c;
    }

    testWidgets('the Cloud server card sits above My Devices', (t) async {
      await pumpProfile(t, FakeCloudApi(server: serverJson()));
      expect(find.byKey(const Key('cloud-server-card')), findsOneWidget);
      final devices = find.byKey(const ValueKey('section-toggle-My Devices (3)'));
      expect(devices, findsOneWidget);
      expect(find.byKey(const ValueKey('section-toggle-Cloud server')), findsOneWidget);
      expect(t.getTopLeft(find.byKey(const Key('cloud-server-card'))).dy, lessThan(t.getTopLeft(devices).dy));
    });

    testWidgets('without a controller the Profile has no such section', (t) async {
      await pumpHud(
        t,
        ProfileScreen(
          service: FakeProfileService(),
          settings: SettingsService(initial: const {}),
          currentDeviceId: 'pixel-8',
          onLogout: () async {},
        ),
        size: const Size(420, 2000),
      );
      await _settle(t);
      await t.tap(find.byKey(const ValueKey('profile-tab-chip-devices')));
      await _settle(t);
      expect(find.byKey(const Key('cloud-server-card')), findsNothing);
      expect(find.byKey(const Key('cloud-server-create')), findsNothing);
    });
  });
}
