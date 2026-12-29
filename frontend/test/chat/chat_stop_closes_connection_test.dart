// Stop must close the connection at once, also while the server is still planning and sends nothing but keep-alives:
// the server ends the run when the connection closes (ISS-0465).
import 'dart:async';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/chat/chat_service.dart';
import 'package:pai_mobile/core/api/api_client.dart';

void main() {
  test('cancelling a reply that has produced no event yet closes the connection', () async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    final asked = Completer<void>();
    final closed = Completer<void>();
    server.listen((request) async {
      final socket = await request.response.detachSocket(writeHeaders: false);
      socket.write('HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\n\r\nretry: 3000\n\n');
      final beat = Timer.periodic(const Duration(milliseconds: 50), (_) => socket.write(': keep-alive\n\n'));
      unawaited(socket.done.catchError((Object _) {}).whenComplete(() {}));
      socket.listen(
        (_) {},
        onError: (Object _) {},
        onDone: () {
          beat.cancel();
          if (!closed.isCompleted) closed.complete();
        },
      );
      asked.complete();
    });

    final service = ChatService(ApiClient(baseUrl: 'http://127.0.0.1:${server.port}'));
    final events = StreamIterator(service.sendMessageStream(deviceId: 'd', message: 'plan something slow'));
    unawaited(events.moveNext());
    await asked.future;
    await Future<void>.delayed(const Duration(milliseconds: 200));
    unawaited(events.cancel());

    await closed.future.timeout(const Duration(seconds: 2));
    await server.close(force: true);
  });
}
