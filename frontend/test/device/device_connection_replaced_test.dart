import 'dart:async';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/device/device_connection_service.dart';

/// Two copies of the app share one device id; the server keeps the newest socket and closes the older one (ISS-0506).
void main() {
  late HttpServer server;
  late StreamController<WebSocket> sockets;

  setUp(() async {
    sockets = StreamController<WebSocket>.broadcast();
    server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    server.listen((request) async => sockets.add(await WebSocketTransformer.upgrade(request)));
  });

  tearDown(() async {
    await server.close(force: true);
    await sockets.close();
  });

  DeviceConnectionService service() => DeviceConnectionService(
    baseUrl: 'http://127.0.0.1:${server.port}',
    deviceId: 'dev-1',
    token: 'token',
    reconnectDelay: const Duration(milliseconds: 20),
  );

  Future<void> reaches(DeviceConnectionService link, DeviceConnectionState wanted) async {
    if (link.state == wanted) return;
    final done = Completer<void>();
    void check() {
      if (link.state == wanted && !done.isCompleted) done.complete();
    }

    link.stateListenable.addListener(check);
    await done.future.timeout(const Duration(seconds: 5));
    link.stateListenable.removeListener(check);
  }

  Future<WebSocket> connected(DeviceConnectionService link, Future<void> Function() connect) async {
    final accepted = sockets.stream.first;
    await connect();
    return accepted.timeout(const Duration(seconds: 5));
  }

  test('a replaced connection waits for the user, who can take it back', () async {
    final link = service();
    final first = await connected(link, link.connect);
    var again = 0;
    final counting = sockets.stream.listen((_) => again++);

    unawaited(first.close(kWsCloseReplaced));
    await reaches(link, DeviceConnectionState.replaced);
    await Future<void>.delayed(link.reconnectDelay * 10);
    expect(again, 0);
    await counting.cancel();

    await connected(link, link.retryNow);
    expect(link.state, DeviceConnectionState.connected);
    link.dispose();
  });

  test('any other close still reconnects by itself', () async {
    final link = service();
    final first = await connected(link, link.connect);
    final next = sockets.stream.first;
    unawaited(first.close(1000));
    await next.timeout(const Duration(seconds: 5));
    await reaches(link, DeviceConnectionState.connected);
    link.dispose();
  });
}
