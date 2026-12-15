// A call that uses a parameter the plugin lists as `unsupported` is refused before the native module runs
// (PAI-ORCH-034 4.7): one capability id has one contract on every platform, and a platform that cannot honour a
// parameter says so instead of silently running without it.
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/plugins/capability_dispatcher.dart';
import 'package:pai_mobile/plugins/models/device_plugin.dart';
import 'package:pai_mobile/plugins/models/plugin_capability.dart';
import 'package:pai_mobile/plugins/models/plugin_info.dart';
import 'package:pai_mobile/plugins/models/plugin_state.dart';
import 'package:pai_mobile/plugins/plugin_installer.dart';
import 'package:pai_mobile/plugins/plugin_registry.dart';
import 'package:pai_mobile/plugins/plugin_repository.dart';
import 'package:pai_mobile/plugins/plugin_service.dart';
import 'package:pai_mobile/plugins/runtime/plugin_runtime.dart';

/// Records every native call; the tests assert none happens for a refused call.
class RecordingRuntime implements PluginRuntime {
  final calls = <String>[];

  @override
  Future<bool> isModuleAvailable(String nativeModule) async => true;

  @override
  Future<Map<String, dynamic>> invoke({
    required String nativeModule,
    required String capability,
    Map<String, dynamic> parameters = const {},
  }) async {
    calls.add('$capability $parameters');
    return {'ok': true};
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class NoInstaller implements PluginInstaller {
  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class NoRepository implements PluginRepository {
  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

final _shellExec = PluginCapability.fromJson({
  'id': 'shell.exec',
  'parameters': {
    'type': 'object',
    'properties': {
      'command': {'type': 'string'},
      'timeout_sec': {'type': 'integer'},
    },
  },
  'unsupported': ['cwd'],
});

PluginRegistry _registry() => PluginRegistry()
  ..add(
    DevicePlugin(
      info: PluginInfo(
        id: 'shell',
        name: 'shell',
        version: '1.0.4',
        type: PluginLanguage.native,
        runtimeKind: RuntimeKind.device,
        runtimeSpec: PluginRuntimeSpec(
          kind: RuntimeKind.device,
          language: PluginLanguage.native,
          nativeModule: 'pai.shell',
        ),
        capabilities: const [],
      ),
      capabilities: [_shellExec],
      state: PluginState.enabled,
    ),
  );

void main() {
  test('the manifest list is read and the names a call uses are found', () {
    expect(_shellExec.unsupported, ['cwd']);
    expect(_shellExec.unsupportedIn({'command': 'ls', 'cwd': '/tmp'}), ['cwd']);
    expect(_shellExec.unsupportedIn({'command': 'ls'}), isEmpty);
    expect(_shellExec.toJson()['unsupported'], ['cwd']);
    expect(PluginCapability.fromJson({'id': 'x'}).unsupported, isEmpty);
  });

  test('the dispatcher refuses the call before the native module runs', () async {
    final runtime = RecordingRuntime();
    final dispatcher = CapabilityDispatcher(
      registry: _registry(),
      installer: NoInstaller(),
      runtime: runtime,
      abi: 'x86_64',
    );
    final out = await dispatcher.invoke(capability: 'shell.exec', parameters: {'command': 'ls', 'cwd': '/tmp'});
    expect(out['ok'], false);
    expect(out['error'], kUnsupportedParameter);
    expect(out['unsupported'], ['cwd']);
    expect(out['message'], contains('cwd'));
    expect(runtime.calls, isEmpty);
  });

  test('the plugin service refuses it too, and runs a call without it', () async {
    final runtime = RecordingRuntime();
    final service = PluginService(
      installer: NoInstaller(),
      repository: NoRepository(),
      runtime: runtime,
      registry: _registry(),
    );
    final refused = await service.invoke('shell.exec', {'command': 'ls', 'cwd': '/tmp'});
    expect(refused['ok'], false);
    expect(refused['error'], kUnsupportedParameter);
    expect(refused['plugin_id'], 'shell');
    expect(runtime.calls, isEmpty);

    await service.invoke('shell.exec', {'command': 'ls'});
    expect(runtime.calls, ['shell.exec {command: ls}']);
  });
}
