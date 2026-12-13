import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/cloud_server/cloud_server.dart';
import 'package:pai_mobile/core/api/api_client.dart';

import 'fake_cloud_api.dart';

void main() {
  group('parsing', () {
    test('a server view becomes plain, labelled state', () {
      final s = CloudServer.tryParse(serverJson())!;
      expect(s.name, 'Heavy jobs');
      expect(s.resources!.label, '2 CPU · 4 GB RAM · 20 GB disk');
      expect(s.statusLabel, 'Running');
      expect(s.canStop, isTrue);
      expect(s.canStart, isFalse);
      expect(s.isBusy, isFalse);
    });

    test('running but not yet connected says so; idle stops are explained', () {
      expect(CloudServer.tryParse(serverJson(online: false))!.statusLabel, 'Running, connecting…');
      expect(CloudServer.tryParse(serverJson(status: 'stopped', reason: 'idle'))!.statusLabel, 'Stopped (it was idle)');
      expect(CloudServer.tryParse(serverJson(status: 'stopped'))!.canStart, isTrue);
      expect(CloudServer.tryParse(serverJson(status: 'failed'))!.canStart, isTrue);
    });

    test('changing states are busy and cannot be removed twice', () {
      for (final st in ['creating', 'starting', 'stopping', 'destroying']) {
        expect(CloudServer.tryParse(serverJson(status: st))!.isBusy, isTrue, reason: st);
      }
      expect(CloudServer.tryParse(serverJson(status: 'destroying'))!.canRemove, isFalse);
    });

    test('rows without an id or device are dropped, never guessed at', () {
      expect(CloudServer.tryParse(null), isNull);
      expect(CloudServer.tryParse({'name': 'x'}), isNull);
      expect(CloudServer.tryParse({'id': 'a'}), isNull);
    });

    test('options: presets, idle range and the default switches; off means null', () {
      final o = CloudServerOptions.tryParse(optionsJson)!;
      expect(o.presets.keys, ['small', 'medium', 'large']);
      expect(o.defaultPreset, 'medium');
      expect(o.idleChoices, [15, 30, 60, 120, 240, 480, 1440]);
      expect(o.defaults, const CloudSwitches(remoteInstall: true, remoteInvoke: true));
      expect(CloudServerOptions.tryParse({'enabled': false}), isNull);
      expect(CloudServerOptions.tryParse({'enabled': true, 'presets': {}}), isNull);
    });

    test('idle choices respect the server range and always include its default', () {
      final o = CloudServerOptions.tryParse({
        ...optionsJson,
        'idle_timeout': {'default': 45, 'min': 20, 'max': 100},
      })!;
      expect(o.idleChoices, [30, 45, 60]);
    });

    test('error messages use the backend sentence, else something plain', () {
      expect(
        cloudServerErrorMessage(
          ApiException(409, {
            'detail': {'code': 'server_limit_reached', 'message': 'You already have a cloud server.'},
          }),
        ),
        'You already have a cloud server.',
      );
      expect(cloudServerErrorMessage(ApiException(500, {'detail': 'boom'})), 'boom');
      expect(cloudServerErrorMessage(ApiException(500, null)), 'The server refused (500).');
      expect(cloudServerErrorMessage(StateError('x')), 'Could not reach the server.');
    });
  });

  group('controller', () {
    test('when the feature is off the section stays hidden and nothing else is asked', () async {
      final api = FakeCloudApi(enabled: false);
      final c = CloudServerController(api: api)..addListener(() {});
      await c.refresh();
      expect(c.loaded, isTrue);
      expect(c.enabled, isFalse);
      expect(c.server, isNull);
      expect(api.calls, ['GET /servers/me']);
    });

    test('refresh loads the server, the form options and the device switches', () async {
      final api = FakeCloudApi(server: serverJson())
        ..device = {'install': false, 'invoke': true, 'terminal': true, 'logs': false};
      final c = CloudServerController(api: api);
      await c.refresh();
      expect(c.server!.name, 'Heavy jobs');
      expect(c.options!.defaultPreset, 'medium');
      expect(
        c.switches,
        const CloudSwitches(remoteInstall: false, remoteInvoke: true, terminal: true, logStreaming: false),
      );
      c.dispose();
    });

    test('create sends the form and the four switches, then tracks the new server', () async {
      final api = FakeCloudApi();
      final c = CloudServerController(api: api);
      await c.refresh();
      final ok = await c.create(
        name: '  Box  ',
        preset: 'large',
        idleTimeoutMinutes: 60,
        switches: const CloudSwitches(remoteInstall: false, remoteInvoke: true, terminal: true, logStreaming: false),
      );
      expect(ok, isTrue);
      expect(api.bodies['POST /servers'], {
        'name': 'Box',
        'preset': 'large',
        'idle_timeout_minutes': 60,
        'allow_remote_install': false,
        'allow_remote_invoke': true,
        'allow_terminal': true,
        'allow_log_streaming': false,
      });
      expect(c.server!.status, 'creating');
      expect(c.switches!.terminal, isTrue);
      c.dispose();
    });

    test('a second server is refused with the backend sentence and nothing changes', () async {
      final api = FakeCloudApi()..failNext = null;
      final c = CloudServerController(api: api);
      await c.refresh();
      api.failNext = ApiException(409, {
        'detail': {'code': 'server_limit_reached', 'message': 'You already have a cloud server.'},
      });
      expect(
        await c.create(name: 'b', preset: 'small', idleTimeoutMinutes: 30, switches: const CloudSwitches()),
        isFalse,
      );
      expect(c.error, 'You already have a cloud server.');
      expect(c.server, isNull);
      c.dispose();
    });

    test('start, stop and remove call their routes and take the answer', () async {
      final api = FakeCloudApi(server: serverJson(status: 'stopped'));
      final c = CloudServerController(api: api);
      await c.refresh();
      await c.start();
      expect(c.server!.status, 'starting');
      await c.stop();
      expect(c.server!.status, 'stopping');
      await c.remove();
      expect(api.calls, containsAllInOrder(['POST /servers/me/start', 'POST /servers/me/stop', 'DELETE /servers/me']));
      c.dispose();
    });

    test('pushed frames update the card with no request; a destroyed frame clears it', () async {
      final api = FakeCloudApi(server: serverJson(status: 'starting', online: false));
      final c = CloudServerController(api: api, pollEvery: const Duration(hours: 1));
      await c.refresh();
      final before = api.refreshes;
      c.apply(serverJson(status: 'running'));
      expect(c.server!.status, 'running');
      c.apply(serverJson(status: 'failed', error: 'Could not start the server: boom'));
      expect(c.server!.error, contains('boom'));
      c.apply({'id': 'someone-else', 'status': 'destroyed'});
      expect(c.server, isNotNull);
      c.apply({'id': 'srv1', 'status': 'destroyed'});
      expect(c.server, isNull);
      c.apply('garbage');
      expect(api.refreshes, before);
      c.dispose();
    });

    test('while the server is changing a slow poll covers a missed frame, and stops once it settles', () async {
      final api = FakeCloudApi(server: serverJson(status: 'starting', online: false));
      final c = CloudServerController(api: api, pollEvery: const Duration(milliseconds: 20));
      await c.refresh();
      final first = api.refreshes;
      api.server = serverJson(status: 'running');
      await Future<void>.delayed(const Duration(milliseconds: 120));
      expect(api.refreshes, greaterThan(first));
      expect(c.server!.status, 'running');
      final settled = api.refreshes;
      await Future<void>.delayed(const Duration(milliseconds: 120));
      expect(api.refreshes, settled, reason: 'no more polling once it is running');
      c.dispose();
    });

    test('a switch change goes to the device route and is rolled back if refused', () async {
      final api = FakeCloudApi(server: serverJson());
      final c = CloudServerController(api: api);
      await c.refresh();
      expect(await c.setSwitch('terminal', true), isTrue);
      expect(api.bodies['PUT /devices/dev-cloud/terminal-access'], {'allow_terminal': true});
      expect(c.switches!.terminal, isTrue);
      expect(await c.setSwitch('install', false), isTrue);
      expect(api.bodies['PUT /devices/dev-cloud/remote-access'], {'allow_remote_install': false});
      expect(await c.setSwitch('invoke', false), isTrue);
      expect(api.bodies['PUT /devices/dev-cloud/remote-access'], {'allow_remote_invoke': false});
      expect(await c.setSwitch('logs', true), isTrue);
      expect(api.bodies['PUT /devices/dev-cloud/log-streaming'], {'allow_log_streaming': true});

      api.failNext = ApiException(403, {'detail': 'nope'});
      expect(await c.setSwitch('terminal', false), isFalse);
      expect(c.switches!.terminal, isTrue, reason: 'shows what is really set');
      expect(c.error, 'nope');
      c.dispose();
    });

    test('a second action while one is running is ignored', () async {
      final api = FakeCloudApi(server: serverJson(status: 'stopped'));
      final c = CloudServerController(api: api);
      await c.refresh();
      final a = c.start();
      final b = await c.start();
      await a;
      expect(b, isFalse);
      expect(api.calls.where((x) => x == 'POST /servers/me/start'), hasLength(1));
      c.dispose();
    });

    test('logs come back as text; a failure becomes the error', () async {
      final api = FakeCloudApi(server: serverJson());
      final c = CloudServerController(api: api);
      await c.refresh();
      expect(await c.logs(), 'hello from the server');
      api.failNext = ApiException(502, {
        'detail': {'code': 'provider_error', 'message': 'The provisioner is not reachable.'},
      });
      expect(await c.logs(), isNull);
      expect(c.error, 'The provisioner is not reachable.');
      c.dispose();
    });

    test('reset forgets everything (sign out)', () async {
      final api = FakeCloudApi(server: serverJson());
      final c = CloudServerController(api: api);
      await c.refresh();
      c.reset();
      expect(c.loaded, isFalse);
      expect(c.server, isNull);
      expect(c.switches, isNull);
      c.dispose();
    });
  });
}
