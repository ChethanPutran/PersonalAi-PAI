// Plugins are kept per ACCOUNT on one install: signing out and in with another account never shows, loads or
// reports the first account's plugins, and the first account gets its own back when it signs in again.
import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/device/device_registration.dart';
import 'package:pai_mobile/plugins/models/device_plugin.dart';
import 'package:pai_mobile/plugins/models/plugin_info.dart';
import 'package:pai_mobile/plugins/models/plugin_state.dart';
import 'package:pai_mobile/plugins/plugin_installer.dart';
import 'package:pai_mobile/plugins/plugin_registry.dart';
import 'package:pai_mobile/plugins/plugin_repository.dart';
import 'package:pai_mobile/plugins/plugin_service.dart';
import 'package:pai_mobile/plugins/plugin_settings.dart';
import 'package:pai_mobile/plugins/runtime/plugin_runtime.dart';
import 'package:shared_preferences/shared_preferences.dart';

/// The backend's rule for `/devices/register`: an id that belongs to the caller is kept; any other id (someone
/// else's, unknown, none) gets a NEW device for the caller.
class _Backend extends ApiClient {
  _Backend() : super(baseUrl: 'http://test', apiPrefix: '/api/v1');

  String account = '';
  final owners = <String, String>{}; // device id -> account
  var _next = 0;

  @override
  Future<dynamic> post(String path, Map<String, dynamic> body, {Map<String, String>? headers}) async {
    expect(path, '/devices/register');
    final asked = body['device_id'] as String?;
    final id = asked != null && owners[asked] == account ? asked : 'dev-${++_next}';
    owners[id] = account;
    return {'device_id': id};
  }
}

Future<String> _signIn(_Backend backend, String account) async {
  backend.account = account;
  return (await DeviceRegistration(backend, accountId: account).register()).id;
}

class _Runtime implements PluginRuntime {
  final unloaded = <String>[];

  @override
  Future<void> unloadNativeModule(String nativeModule) async => unloaded.add(nativeModule);

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class _Installer implements PluginInstaller {
  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class _Repo implements PluginRepository {
  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

DevicePlugin _plugin(String id, String module) => DevicePlugin(
  info: PluginInfo(
    id: id,
    name: id,
    version: '1.0.0',
    type: PluginLanguage.kotlin,
    runtimeKind: RuntimeKind.device,
    runtimeSpec: PluginRuntimeSpec(kind: RuntimeKind.device, language: PluginLanguage.kotlin, nativeModule: module),
    capabilities: const [],
  ),
  capabilities: const [],
  state: PluginState.enabled,
);

void main() {
  TestWidgetsFlutterBinding.ensureInitialized(); // the runtime test mocks the plugin method channel
  late Directory support;

  setUp(() async {
    SharedPreferences.setMockInitialValues({});
    support = await Directory.systemTemp.createTemp('pai_account_scope');
  });
  tearDown(() async {
    if (await support.exists()) await support.delete(recursive: true);
  });

  PluginInstaller installerFor(String? account) =>
      PluginInstaller(PluginRepository(api: _Backend()), accountId: account, supportDirectory: () async => support);

  group('device id', () {
    test('each account keeps its own device and gets the same one back after another account used the app', () async {
      final backend = _Backend();
      final a = await _signIn(backend, 'acct-a');
      final b = await _signIn(backend, 'acct-b');
      expect(b, isNot(a), reason: 'the backend never hands one account another account\'s device');
      expect(await _signIn(backend, 'acct-a'), a, reason: 'A comes back to ITS device (and the plugins recorded for it)');
      expect(await _signIn(backend, 'acct-b'), b);
    });

    test('the shared id of an older app version goes only to the account that owns that device', () async {
      SharedPreferences.setMockInitialValues({DeviceRegistration.sharedKey: 'dev-old'});
      final backend = _Backend()..owners['dev-old'] = 'acct-a';

      backend.account = 'acct-b';
      final regB = DeviceRegistration(backend, accountId: 'acct-b');
      expect((await regB.register()).id, isNot('dev-old'));
      expect(regB.adoptedSharedDevice, isFalse);
      expect((await SharedPreferences.getInstance()).getString(DeviceRegistration.sharedKey), 'dev-old',
          reason: 'still there for its owner');

      backend.account = 'acct-a';
      final regA = DeviceRegistration(backend, accountId: 'acct-a');
      expect((await regA.register()).id, 'dev-old');
      expect(regA.adoptedSharedDevice, isTrue);
      expect((await SharedPreferences.getInstance()).getString(DeviceRegistration.sharedKey), isNull);

      // Signing in again later is a plain sign-in, not a second adoption.
      final again = DeviceRegistration(backend, accountId: 'acct-a');
      expect((await again.register()).id, 'dev-old');
      expect(again.adoptedSharedDevice, isFalse);
    });
  });

  group('installed plugins', () {
    test('each account has its own plugin folder, so another account sees none of them', () async {
      final a = installerFor('acct-a');
      final b = installerFor('acct-b');
      expect((await a.pluginsRoot()).path, isNot((await b.pluginsRoot()).path));
      await File('${(await a.pluginsRoot()).path}/installed.json').writeAsString('{"camera": {"version": "1.0.0"}}');
      expect((await a.readInstalled()).keys, ['camera']);
      expect(await b.readInstalled(), isEmpty);
    });

    test('the shared folder of an older app version moves to its owner only, never over what is there', () async {
      final shared = Directory('${support.path}/${PluginInstaller.sharedFolderName}');
      await Directory('${shared.path}/camera/1.0.0').create(recursive: true);
      await File('${shared.path}/installed.json').writeAsString('{"camera": {"version": "1.0.0"}}');
      final a = installerFor('acct-a');
      await Directory('${(await a.pluginsRoot()).path}/files').create(recursive: true);
      await Directory('${shared.path}/files').create();

      expect(await a.adoptSharedPlugins(), 2); // camera + installed.json; files was already the account's
      expect((await a.readInstalled()).keys, ['camera']);
      expect(Directory('${(await a.pluginsRoot()).path}/camera/1.0.0').existsSync(), isTrue);
      expect(Directory('${shared.path}/camera').existsSync(), isFalse);
      expect(Directory('${shared.path}/files').existsSync(), isTrue, reason: 'never overwritten');
      expect(await installerFor('acct-b').readInstalled(), isEmpty);
    });

    test('an account id cannot name a folder outside the accounts folder', () {
      expect(() => installerFor('../acct'), throwsA(isA<PluginRepositoryException>()));
      expect(() => installerFor('a/b'), throwsA(isA<PluginRepositoryException>()));
    });
  });

  group('plugin settings', () {
    test('are kept per account; the shared ones go to the account that adopts the shared plugins', () async {
      SharedPreferences.setMockInitialValues({'${PluginConfigStore.sharedPrefix}camera': '{"quality": 1}'});
      final a = PluginConfigStore(accountId: 'acct-a');
      final b = PluginConfigStore(accountId: 'acct-b');
      expect(await b.get('camera'), isNull);

      expect(await a.adoptShared(), 1);
      expect(await a.get('camera'), {'quality': 1});
      expect(await b.get('camera'), isNull);
      expect((await SharedPreferences.getInstance()).containsKey('${PluginConfigStore.sharedPrefix}camera'), isFalse);

      await b.save('camera', {'quality': 2});
      expect(await a.get('camera'), {'quality': 1});
      expect(await b.get('camera'), {'quality': 2});
    });
  });

  test('every plugin load names the signed-in account (Android keeps each account\'s plugin files apart)', () async {
    final artifact = File('${support.path}/plugin.dex')..writeAsBytesSync([0x64, 0x65, 0x78, 0x0a]);
    Map<Object?, Object?>? sent;
    const channel = MethodChannel('pai/plugin_runtime');
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMethodCallHandler(channel, (call) async {
      sent = call.arguments as Map<Object?, Object?>;
      return <String, dynamic>{'ok': true, 'name': 'pai.camera', 'capabilities': <String>[]};
    });
    addTearDown(() => TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMethodCallHandler(channel, null));

    await PluginRuntime(accountId: 'acct-a').loadNativeModule(
      nativeModule: 'pai.camera',
      artifactPath: artifact.path,
      entrypoint: 'com.pai.plugins.camera.CameraPlugin',
      capabilities: const [],
      permissions: const [],
      type: 'kotlin',
    );
    expect(sent?['accountId'], 'acct-a');

    await PluginRuntime().loadNativeModule(
      nativeModule: 'pai.camera',
      artifactPath: artifact.path,
      entrypoint: 'com.pai.plugins.camera.CameraPlugin',
      capabilities: const [],
      permissions: const [],
      type: 'kotlin',
    );
    expect(sent?.containsKey('accountId'), isFalse);
  });

  test('signing out unloads every plugin of the session and forgets it', () async {
    final runtime = _Runtime();
    final registry = PluginRegistry()
      ..add(_plugin('camera', 'pai.camera'))
      ..add(_plugin('files_android', 'pai.files'));
    final service = PluginService(installer: _Installer(), repository: _Repo(), runtime: runtime, registry: registry);

    await service.unloadAllForSignOut();

    expect(runtime.unloaded, unorderedEquals(['pai.camera', 'pai.files']));
    expect(registry.all(), isEmpty);
  });
}
