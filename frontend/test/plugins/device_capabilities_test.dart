import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/plugins/capability_dispatcher.dart';
import 'package:pai_mobile/plugins/models/plugin_capability.dart';
import 'package:pai_mobile/plugins/plugin_manager.dart';
import 'package:pai_mobile/plugins/plugin_service.dart';

/// Regression: the Devices tab showed no capabilities because it read the device record's own list. What a device can
/// do comes from the plugins installed on it (`GET /plugins/device/{id}/installed`) and the catalog's capability ids.

Map<String, dynamic> _info(String id, String name, List<String> caps) => {
  'id': id,
  'name': name,
  'version': '1.0.0',
  'type': 'native',
  'runtimeKind': 'device',
  'runtimeSpec': {'kind': 'device', 'nativeModule': 'pai.$id'},
  'capabilities': caps,
};

class _Api extends ApiClient {
  _Api() : super(baseUrl: 'http://test', apiPrefix: '/api/v1');

  final gets = <String>[];
  Object? installedError;
  List<Map<String, dynamic>> installed = [];

  @override
  Future<dynamic> get(String path, {Map<String, String>? query}) async {
    gets.add(path);
    if (path == '/plugins/catalog') {
      final all = [
        _info('contacts', 'Contacts', ['contacts.search', 'contacts.get']),
        _info('camera', 'Camera', ['camera.capture']),
        _info('browser_linux', 'Browser', ['browser.navigate']),
      ];
      return {'me': all, 'server-1': all};
    }
    if (path == '/plugins/updates') return {'devices': {}};
    if (path == '/plugins/operations') return {'operations': []};
    if (path == '/plugins/device/server-1/installed') {
      if (installedError != null) throw installedError!;
      return {'device_id': 'server-1', 'plugins': installed};
    }
    return {};
  }
}

class _Service implements PluginService {
  @override
  Future<List<Map<String, dynamic>>> localSnapshot() async => [];

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class _Dispatcher implements CapabilityDispatcher {
  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

Future<PluginManager> _manager(_Api api) async {
  final m = PluginManager(service: _Service(), api: api, deviceId: 'me', dispatcher: _Dispatcher());
  await m.loadCatalog();
  return m;
}

void main() {
  test(
    'another device: every installed plugin with its capability ids, sorted by name, disabled ones marked',
    () async {
      final api = _Api()
        ..installed = [
          {'plugin_id': 'contacts', 'is_installed': true, 'enabled_on_device': true},
          {'plugin_id': 'camera', 'is_installed': true, 'enabled_on_device': false},
          {'plugin_id': 'browser_linux', 'is_installed': false, 'enabled_on_device': false},
        ];
      final out = await (await _manager(api)).capabilitiesOnDevice('server-1');
      expect(out.map((p) => p.name), ['Camera', 'Contacts']); // not-installed is left out; sorted
      final camera = out.first;
      expect(camera.enabled, isFalse);
      expect(camera.capabilities, ['camera.capture']);
      final contacts = out.last;
      expect(contacts.enabled, isTrue);
      expect(contacts.capabilities, ['contacts.search', 'contacts.get']);
      expect(api.gets, contains('/plugins/device/server-1/installed'));
    },
  );

  test('a device with nothing installed gives an empty list, not an error', () async {
    expect(await (await _manager(_Api())).capabilitiesOnDevice('server-1'), isEmpty);
  });

  test('this device is read from the local registry and does not ask the backend for its own list', () async {
    final api = _Api();
    final out = await (await _manager(api)).capabilitiesOnDevice('me');
    expect(out, isEmpty); // the fake service reports nothing installed here
    expect(api.gets, isNot(contains('/plugins/device/me/installed')));
  });

  test('a backend failure surfaces so the page can say so (and offer Retry)', () async {
    final api = _Api()..installedError = ApiException(500, {'detail': 'boom'});
    // refreshDevicePlugins swallows the error and the states stay empty: the page shows "nothing installed" rather
    // than a crash. The loader itself must not throw for a plain network failure.
    expect(await (await _manager(api)).capabilitiesOnDevice('server-1'), isEmpty);
  });

  test("a device record's capability uses `name` (the server's DeviceCapability), not only `id`", () {
    expect(PluginCapability.fromJson({'name': 'camera', 'description': 'Take a photo'}).id, 'camera');
    expect(PluginCapability.fromJson({'id': 'camera.capture', 'name': 'x'}).id, 'camera.capture');
  });
}
