import 'dart:ffi';
import 'dart:io';

import 'package:ffi/ffi.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/plugins/runtime/desktop_files_guard.dart';
import 'package:pai_mobile/plugins/runtime/plugin_runtime.dart';
import 'package:pai_mobile/plugins/runtime/process_env.dart';

String? _getenv(String name) => using((arena) {
  final get = DynamicLibrary.process()
      .lookupFunction<Pointer<Utf8> Function(Pointer<Utf8>), Pointer<Utf8> Function(Pointer<Utf8>)>('getenv');
  final value = get(name.toNativeUtf8(allocator: arena));
  return value == nullptr ? null : value.toDartString();
});

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  late Directory home;
  late Map<String, dynamic>? settings;
  late List<String?> env;
  late DesktopFilesGuard guard;

  setUp(() {
    home = Directory(Directory.systemTemp.createTempSync('pai_guard_').resolveSymbolicLinksSync());
    Directory('${home.path}/Desktop/private').createSync(recursive: true);
    settings = {
      'allowedPaths': ['~/Documents', '~/Desktop'],
      'deniedPaths': ['~/Desktop/private'],
    };
    env = [];
    guard = DesktopFilesGuard(config: () async => settings, home: home.path, setEnv: (_, value) => env.add(value));
  });
  tearDown(() => home.deleteSync(recursive: true));

  Future<Object?> code(String capability, Map<String, dynamic> parameters) async =>
      (await guard.check(capability, parameters))?['error'];

  test('the plugin gets the folders the owner chose, Desktop included (ISS-0486)', () async {
    expect(await code('files.read', {'path': '${home.path}/Desktop/flutter/version'}), isNull);
    expect(await code('files.read', {'path': '~/Desktop/flutter/version'}), isNull);
    expect(env, ['${home.path}/Documents;${home.path}/Desktop'], reason: 'set once, not on every call');
  });

  test('a changed setting applies to the next call', () async {
    await guard.check('files.list', {'path': '~/Desktop'});
    settings = {
      'allowedPaths': ['~/Documents'],
    };
    expect(await code('files.list', {'path': '~/Desktop'}), 'path_outside_allowed_roots');
    settings = null; // no settings: the plugin's own list
    expect(await code('files.list', {'path': '/tmp/pai'}), isNull);
    expect(env.last, isNull);
  });

  test('denied folders, links out of a folder and read-only are refused', () async {
    expect(await code('files.read', {'path': '~/Desktop/private/key'}), 'path_denied');
    Link('${home.path}/Desktop/out').createSync('/etc');
    expect(await code('files.read', {'path': '~/Desktop/out/passwd'}), 'path_outside_allowed_roots');
    expect(await code('files.copy', {'source': '~/Desktop/a', 'destination': '/etc/a'}), 'path_outside_allowed_roots');
    expect(
      await code('files.read_many', {
        'paths': ['~/Desktop/a', '/etc/passwd'],
      }),
      'path_outside_allowed_roots',
    );
    settings!['readOnly'] = true;
    expect(await code('files.write', {'path': '~/Desktop/a'}), 'path_denied');
    expect(await code('files.read', {'path': '~/Desktop/a'}), isNull);
  });

  test('the variable reaches native code', () {
    setProcessEnv('PAI_GUARD_TEST', '/a;/b');
    expect(_getenv('PAI_GUARD_TEST'), '/a;/b');
    setProcessEnv('PAI_GUARD_TEST', null);
    expect(_getenv('PAI_GUARD_TEST'), isNull);
  });

  test('the runtime asks the guard of that module only, and a refusal never reaches the plugin', () async {
    const channel = MethodChannel('pai/plugin_runtime');
    final messenger = TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
    final calls = <String>[];
    messenger.setMockMethodCallHandler(channel, (call) async {
      calls.add((call.arguments as Map)['nativeModule'] as String);
      return {'ok': true};
    });
    addTearDown(() => messenger.setMockMethodCallHandler(channel, null));
    final runtime = PluginRuntime(invokeGuards: {DesktopFilesGuard.nativeModule: guard.check});
    Future<Map<String, dynamic>> read(String module) =>
        runtime.invoke(nativeModule: module, capability: 'files.read', parameters: {'path': '/etc/passwd'});
    expect((await read('pai.files'))['error'], 'path_outside_allowed_roots');
    expect(calls, isEmpty);
    expect((await read('pai.other'))['ok'], true);
    expect(calls, ['pai.other']);
  });
}
