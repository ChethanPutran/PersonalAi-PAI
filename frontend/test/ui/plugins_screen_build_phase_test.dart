import 'package:flutter/scheduler.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/plugins/builtin_plugins.dart';
import 'package:pai_mobile/ui/plugins/plugins_screen.dart';

import 'fakes.dart';
import 'golden_harness.dart';

/// ISS-0499: the Capabilities screen is built while the app itself is building (every tab is built again when the
/// phone's More page closes). If it calls back into the app or notifies listeners during that build, a release build
/// keeps the app marked dirty without ever building it again, and the app stops following the selected tab. A debug
/// build refuses the call with an assert that the screen swallowed, so only the phase it is called in shows it here.
class _Api extends ApiClient {
  _Api() : super(baseUrl: 'http://test', apiPrefix: '/api/v1');

  @override
  Future<dynamic> get(String path, {Map<String, String>? query}) async => {'plugins': const []};
}

void main() {
  testWidgets('refreshes devices and loads built-in plugins only after its first frame', (t) async {
    final refreshedIn = <SchedulerPhase>[];
    final notifiedIn = <SchedulerPhase>[];
    final builtins = BuiltinPluginsController(api: _Api())
      ..addListener(() => notifiedIn.add(SchedulerBinding.instance.schedulerPhase));

    await pumpHud(
      t,
      PluginsScreen(
        manager: FakePluginManager(),
        deviceRepository: FakeDeviceRepository([device('desk-linux', 'Desk Linux', 'linux')]),
        thisDevice: device('pixel-8', 'Pixel 8', 'android', current: true),
        builtinPlugins: builtins,
        onRefreshDevices: () async => refreshedIn.add(SchedulerBinding.instance.schedulerPhase),
      ),
      look: AppLook.quiet,
    );

    expect(refreshedIn, isNotEmpty, reason: 'the screen still refreshes the device list when it opens');
    expect(notifiedIn, isNotEmpty, reason: 'the screen still loads the built-in plugins when it opens');
    expect(refreshedIn, everyElement(isNot(SchedulerPhase.persistentCallbacks)));
    expect(notifiedIn, everyElement(isNot(SchedulerPhase.persistentCallbacks)));
  });
}
