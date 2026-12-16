import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/appearance/appearance_service.dart';
import 'package:pai_mobile/core/api/api_client.dart';

class _Api extends ApiClient {
  _Api(this.answer) : super(baseUrl: 'http://test', apiPrefix: '/api/v1');

  Object? answer;
  final calls = <String>[];

  @override
  Future<dynamic> get(String path, {Map<String, String>? query}) async {
    calls.add(path);
    final a = answer;
    if (a is Exception) throw a;
    return a;
  }
}

void main() {
  group('AppLook.fromWire', () {
    test('known values, null and unknown', () {
      expect(AppLook.fromWire('hud'), AppLook.hud);
      expect(AppLook.fromWire('quiet'), AppLook.quiet);
      expect(AppLook.fromWire(null), AppLook.quiet);
      expect(AppLook.fromWire('neon'), AppLook.unknown);
      expect(AppLook.unknown.effective, AppLook.quiet, reason: 'an unknown look is drawn as the default');
    });
  });

  group('AppearanceService', () {
    test('restores the stored look without writing it back', () async {
      final writes = <String>[];
      final s = AppearanceService(read: () async => 'hud', write: (w) async => writes.add(w));
      await s.restore();
      expect(s.look, AppLook.hud);
      expect(writes, isEmpty);
    });

    test('asks the server, notifies on a change and stores the answer', () async {
      final writes = <String>[];
      final s = AppearanceService(write: (w) async => writes.add(w));
      var notified = 0;
      s.addListener(() => notified++);
      final api = _Api({'look': 'hud'});
      await s.refresh(api);
      expect(api.calls, ['/appearance']);
      expect(s.look, AppLook.hud);
      expect(notified, 1);
      expect(writes, ['hud']);
      await s.refresh(api); // same answer: no rebuild
      expect(notified, 1);
    });

    test('offline or a bad answer keeps the current look', () async {
      final s = AppearanceService(initial: AppLook.hud);
      await s.refresh(_Api(Exception('offline')));
      expect(s.look, AppLook.hud);
      await s.refresh(_Api('not a map'));
      expect(s.look, AppLook.hud);
    });

    test('an unknown look from a newer server is drawn as the default', () async {
      final s = AppearanceService(initial: AppLook.hud);
      await s.refresh(_Api({'look': 'neon'}));
      expect(s.look, AppLook.quiet);
    });

    test('an unreadable store keeps the default', () async {
      final s = AppearanceService(read: () async => throw Exception('corrupt'));
      await s.restore();
      expect(s.look, AppLook.quiet);
    });
  });
}
