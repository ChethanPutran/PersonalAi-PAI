// ISS-0442: a stream URL carries a single-use ticket, not the login token; an older server still gets `?token=`.
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/core/redact.dart';

class _Api extends ApiClient {
  _Api(this.reply) : super(baseUrl: 'http://h');
  final Object? Function() reply;
  final posts = <String>[];
  String? token = 'jwt-1';

  @override
  String? get authToken => token;

  @override
  Future<dynamic> post(String path, Map<String, dynamic> body, {Map<String, String>? headers}) async {
    posts.add(path);
    return reply();
  }
}

void main() {
  test('asks the server for a ticket and puts only the ticket in the query', () async {
    final api = _Api(() => {'ticket': 'tk', 'expires_in': 60});
    expect(await api.streamAuthQuery(), {'ticket': 'tk'});
    expect(api.posts, ['/auth/stream-ticket']);
  });

  test('a server without tickets (or a failed call) falls back to the login token', () async {
    expect(await _Api(() => throw Exception('404')).streamAuthQuery(), {'token': 'jwt-1'});
    expect(await _Api(() => null).streamAuthQuery(), {'token': 'jwt-1'});
  });

  test('signed out: nothing, and no call', () async {
    final api = _Api(() => {'ticket': 'tk'})..token = null;
    expect(await api.streamAuthQuery(), isEmpty);
    expect(api.posts, isEmpty);
  });

  test('log lines never show a ticket or a token', () {
    expect(redactUrl('wss://h/x?ticket=abc&y=1'), 'wss://h/x?ticket=<redacted>&y=1');
    expect(redactUrl('wss://h/x?a=1&token=jwt'), 'wss://h/x?a=1&token=<redacted>');
  });
}
