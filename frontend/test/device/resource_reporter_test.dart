import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/device/resource_reporter.dart';
import 'package:pai_mobile/device/resource_sharing.dart';

class _Api extends ApiClient {
  _Api() : super(baseUrl: 'http://test', apiPrefix: '/api/v1');
  final puts = <String, Map<String, dynamic>>{};
  Object? failWith;
  Map<String, dynamic> reply = {'allow_resource_reporting': true};

  @override
  Future<dynamic> put(String path, Map<String, dynamic> body) async {
    if (failWith != null) throw failWith!;
    puts[path] = body;
    return reply;
  }

  @override
  Future<dynamic> get(String path, {Map<String, String>? query}) async => reply;
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  const channel = MethodChannel('pai/resources');
  final messenger = TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;

  void mock(Future<Object?> Function(MethodCall) h) => messenger.setMockMethodCallHandler(channel, h);
  tearDown(() => messenger.setMockMethodCallHandler(channel, null));

  final fixedNow = DateTime.utc(2026, 1, 2, 3, 4, 5);

  group('ResourceReporter', () {
    test('builds the contract sample, drops nulls, adds rtt', () async {
      mock(
        (c) async => c.method == 'sample'
            ? {
                'v': 1,
                'cpu': {'percent': null, 'load1': null, 'cores': 8},
                'memory': {'total': 100, 'available': 40},
                'disk': null,
                'network': {'kind': 'wifi', 'metered': false, 'rx_bps': null, 'tx_bps': 5.0},
                'battery': {'percent': 80.0, 'charging': true, 'power_save': false},
                'thermal': 'light',
                'pai': {'cpu_percent': 1.5, 'rss': 1000},
              }
            : null,
      );
      final r = ResourceReporter(clock: () => fixedNow)..lastRttMs = 12.5;
      final s = (await r.readSample())!;
      expect(s['v'], 1);
      expect(s['sampled_at'], '2026-01-02T03:04:05.000Z');
      expect(s['gpus'], isEmpty);
      expect(s.containsKey('disk'), isFalse); // unknown stays absent, never a fake zero
      expect((s['network'] as Map)['rtt_ms'], 12.5);
      expect((s['cpu'] as Map)['percent'], isNull);
      expect(s['thermal'], 'light');
      expect((s['battery'] as Map)['charging'], true);
    });

    test('no channel (not Android) -> nothing, no throw', () async {
      final r = ResourceReporter();
      expect(await r.readSample(), isNull);
      expect(await r.profile(), isNull);
      expect(await r.heartbeatFields(), isEmpty);
    });

    test('a failing channel never throws', () async {
      mock((c) async => throw PlatformException(code: 'boom'));
      expect(await ResourceReporter().heartbeatFields(), isEmpty);
    });

    test('heartbeat fields follow the switch; profile on first beat and every Nth', () async {
      mock(
        (c) async => c.method == 'sample'
            ? {
                'memory': {'total': 1, 'available': 1},
              }
            : {'cpu_model': 'x', 'cores': 4, 'ram_total': 9, 'has_battery': true, 'os': 'Android 14 (API 34)'},
      );
      final r = ResourceReporter(profileEvery: 3);
      final first = await r.heartbeatFields();
      expect(first.keys, containsAll(['resources', 'profile']));
      expect((first['profile'] as Map)['os'], 'Android 14 (API 34)');
      expect((await r.heartbeatFields()).containsKey('profile'), isFalse);
      expect((await r.heartbeatFields()).containsKey('profile'), isFalse);
      expect((await r.heartbeatFields()).containsKey('profile'), isTrue); // 4th beat = 1 + 3
      r.connectionStarted();
      expect((await r.heartbeatFields()).containsKey('profile'), isTrue); // after a reconnect

      r.applySwitches({'allow_resource_reporting': false});
      expect(r.enabled, isFalse);
      expect(await r.heartbeatFields(), isEmpty); // owner turned it off: nothing attached
      r.applySwitches({'allow_terminal': true}); // unrelated switches / garbage change nothing
      r.applySwitches('garbage');
      expect(r.enabled, isFalse);
      r.applySwitches({'allow_resource_reporting': true});
      expect((await r.heartbeatFields()).containsKey('resources'), isTrue);
    });

    test('default is on', () => expect(ResourceReporter().enabled, isTrue));
  });

  group('ResourceSharing REST + controller', () {
    test('GET/PUT paths and bodies; the backend value is applied to the reporter', () async {
      final api = _Api();
      final reporter = ResourceReporter();
      final c = ResourceSharingController(api: ResourceSharingApi(api), deviceId: 'd1', reporter: reporter);
      expect(c.allowed, isTrue); // default on before the backend has answered

      api.reply = {'allow_resource_reporting': false};
      await c.refresh();
      expect(c.allowed, isFalse);
      expect(reporter.enabled, isFalse);

      api.reply = {'allow_resource_reporting': true};
      await c.set(true);
      expect(api.puts['/devices/d1/resource-reporting'], {'allow_resource_reporting': true});
      expect(c.allowed, isTrue);
      expect(reporter.enabled, isTrue);
    });

    test('a failed save keeps the old value and shows a plain error', () async {
      final api = _Api()..failWith = Exception('offline');
      final reporter = ResourceReporter();
      final c = ResourceSharingController(api: ResourceSharingApi(api), deviceId: 'd1', reporter: reporter);
      await c.set(false);
      expect(c.allowed, isTrue);
      expect(reporter.enabled, isTrue);
      expect(c.error, isNotNull);
      expect(c.saving, isFalse);
    });
  });
}
