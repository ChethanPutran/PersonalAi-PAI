import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/plugins/models/device_plugin.dart';
import 'package:pai_mobile/plugins/models/plugin_capability.dart';
import 'package:pai_mobile/plugins/models/plugin_info.dart';
import 'package:pai_mobile/plugins/plugin_installer.dart';
import 'package:pai_mobile/plugins/plugin_registry.dart';
import 'package:pai_mobile/plugins/plugin_repository.dart';
import 'package:pai_mobile/plugins/plugin_service.dart';
import 'package:pai_mobile/plugins/runtime/plugin_runtime.dart';

/// A native side that loads everything and counts how often Location was offered.
class _Runtime implements PluginRuntime {
  int offered = 0;

  @override
  Future<String> getAbi() async => 'x86_64';

  @override
  Future<void> unloadNativeModule(String nativeModule) async {}

  @override
  Future<Map<String, dynamic>> loadNativeModule({
    required String nativeModule,
    required String artifactPath,
    required String entrypoint,
    required List<String> capabilities,
    required List<String> permissions,
    String type = 'native',
    Map<String, dynamic>? config,
  }) async => {'ok': true};

  @override
  Future<bool> turnOnLocation() async {
    offered++;
    return false; // "No thanks"
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class _Installer implements PluginInstaller {
  final File artifact;
  _Installer(this.artifact);

  @override
  Future<Map<String, dynamic>> readInstalled() async => {
    for (final id in ['location', 'camera']) id: {'version': '1.0.0', 'enabled': false},
  };

  @override
  Future<File> resolveNativeArtifact({
    required String id,
    required String version,
    required String platform,
    String? abi,
    PlatformSpec? platformSpec,
  }) async => artifact;

  @override
  Future<void> setEnabled(String id, bool enabled) async {}

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class _Repository implements PluginRepository {
  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

DevicePlugin _plugin(String id) => DevicePlugin(
  info: PluginInfo(
    id: id,
    name: id,
    version: '1.0.0',
    type: PluginLanguage.kotlin,
    runtimeKind: RuntimeKind.device,
    runtimeSpec: PluginRuntimeSpec(kind: RuntimeKind.device, language: PluginLanguage.kotlin, nativeModule: 'pai.$id'),
    capabilities: const [],
    permissions: [id],
    platformSpecs: [PlatformSpec(platform: Platform.operatingSystem, artifact: 'a', entrypoint: 'E')],
  ),
  capabilities: [
    PluginCapability.fromJson({'id': '$id.get', 'description': id}),
  ],
);

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  late Directory dir;
  late _Runtime runtime;
  late PluginService service;

  setUp(() async {
    dir = await Directory.systemTemp.createTemp('pai_location');
    runtime = _Runtime();
    service = PluginService(
      installer: _Installer(await File('${dir.path}/a').create()),
      repository: _Repository(),
      runtime: runtime,
      registry: PluginRegistry()
        ..add(_plugin('location'))
        ..add(_plugin('camera')),
    );
  });
  tearDown(() => dir.delete(recursive: true));

  Future<bool> allow({required pluginName, required nativeModule, required permissions}) async => true;

  test('switching on a plugin that reads the position offers to turn Location on; a no changes nothing', () async {
    expect(await service.enable('location', onPermissionConsent: allow), isTrue);
    expect(runtime.offered, 1);
  });

  test('a plugin that does not read the position offers nothing', () async {
    expect(await service.enable('camera', onPermissionConsent: allow), isTrue);
    expect(runtime.offered, 0);
  });

  test('loading the plugins again when the app starts offers nothing', () async {
    expect(await service.enable('location'), isTrue);
    expect(runtime.offered, 0);
  });

  test('a platform without a Location switch answers false and never throws', () async {
    const channel = MethodChannel('pai/plugin_runtime');
    final messenger = TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
    addTearDown(() => messenger.setMockMethodCallHandler(channel, null));
    expect(await PluginRuntime().turnOnLocation(), isFalse);
    messenger.setMockMethodCallHandler(channel, (call) async => throw PlatformException(code: 'BOOM'));
    expect(await PluginRuntime().turnOnLocation(), isFalse);
    messenger.setMockMethodCallHandler(channel, (call) async => call.method == 'turnOnLocation');
    expect(await PluginRuntime().turnOnLocation(), isTrue);
  });
}
