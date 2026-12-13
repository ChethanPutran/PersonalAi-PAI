import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/plugins/capability_dispatcher.dart';
import 'package:pai_mobile/plugins/plugin_manager.dart';
import 'package:pai_mobile/plugins/plugin_service.dart';

/// Regression: "Test capabilities" on a plugin that is installed on ANOTHER device said "No capability definitions
/// available" because only capability ids were known there. The full definitions come from the backend manifest.

class _Api extends ApiClient {
  _Api() : super(baseUrl: 'http://test', apiPrefix: '/api/v1');

  final gets = <(String, Map<String, String>?)>[];
  bool fail = false;

  @override
  Future<dynamic> get(String path, {Map<String, String>? query}) async {
    gets.add((path, query));
    if (path == '/plugins/browser_linux/manifest.json') {
      if (fail) throw ApiException(404, {'detail': 'plugin manifest not found: browser_linux'});
      return {
        'id': 'browser_linux',
        'capabilities': [
          {
            'id': 'browser.navigate',
            'description': 'Open a page',
            'requireConfirmation': true,
            'risk': 'medium',
            'permissions': ['network'],
            'parameters': {
              'type': 'object',
              'properties': {
                'url': {'type': 'string'},
              },
              'required': ['url'],
            },
          },
          {'id': 'browser.screenshot'},
        ],
      };
    }
    return {};
  }
}

class _Service implements PluginService {
  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class _Dispatcher implements CapabilityDispatcher {
  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

PluginManager _manager(_Api api) =>
    PluginManager(service: _Service(), api: api, deviceId: 'me', dispatcher: _Dispatcher());

void main() {
  test('the full capability definitions of a plugin on another device come from the backend manifest', () async {
    final api = _Api();
    final caps = await _manager(api).remoteCapabilities('server-1', 'browser_linux');
    expect(api.gets.single.$1, '/plugins/browser_linux/manifest.json');
    expect(caps.map((c) => c.id), ['browser.navigate', 'browser.screenshot']);
    final nav = caps.first;
    expect(nav.requireConfirmation, isTrue);
    expect(nav.properties.keys, ['url']);
    expect(nav.permissions, ['network']);
  });

  test('a manifest that cannot be loaded is an error the screen can show, not an empty list', () async {
    final api = _Api()..fail = true;
    await expectLater(_manager(api).remoteCapabilities('server-1', 'browser_linux'), throwsA(isA<ApiException>()));
  });
}
