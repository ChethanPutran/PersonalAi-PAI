// lib/terminal/terminal_api.dart
//
// The backend's /terminal API as the app uses it. Opening a terminal is always an explicit user action: the owner's
// switch for the device must be on and the account password is typed again for every session.
import '../channels/channel_api.dart' show ChannelRefusal;
import '../core/api/api_client.dart';

class TerminalOpened {
  const TerminalOpened({required this.sessionId, required this.ticket});
  final String sessionId;
  final String ticket;
}

abstract class TerminalApi {
  Future<TerminalOpened> open(String deviceId, String password);
  Future<void> close(String sessionId);
  Uri streamUri(String sessionId, String ticket, int cols, int rows);

  /// The owner's switch for one device: may a shell be opened on it?
  Future<bool> access(String deviceId);
  Future<bool> setAccess(String deviceId, bool allow);
}

/// Plain words for a failed call: the server's `detail` when it gave one.
ChannelRefusal terminalRefusalFrom(Object error) {
  if (error is ChannelRefusal) return error;
  if (error is ApiException) {
    final body = error.body;
    final detail = body is Map ? body['detail'] : null;
    if (detail is String && detail.isNotEmpty) return ChannelRefusal(detail, status: error.statusCode);
    return ChannelRefusal(switch (error.statusCode) {
      401 => 'Please sign in again.',
      404 => 'That device was not found.',
      409 => 'The device is offline.',
      429 => 'Too many wrong passwords. Try again in a few minutes.',
      503 => 'The terminal is not available on this server.',
      _ => 'The server could not do that (${error.statusCode}).',
    }, status: error.statusCode);
  }
  return ChannelRefusal("Couldn't reach the server. Check your connection and try again.");
}

/// True when the refusal is "the owner's switch is off" (the dialog then offers to turn it on).
bool isSwitchOff(ChannelRefusal r) => r.status == 403 && r.message.toLowerCase().contains('turned off');

class HttpTerminalApi implements TerminalApi {
  HttpTerminalApi(this.api);
  final ApiClient api;

  static Map<String, dynamic> _map(dynamic v) => v is Map ? Map<String, dynamic>.from(v) : <String, dynamic>{};

  Future<T> _guard<T>(Future<T> Function() call) async {
    try {
      return await call();
    } catch (e) {
      throw terminalRefusalFrom(e);
    }
  }

  @override
  Future<TerminalOpened> open(String deviceId, String password) => _guard(() async {
        final m = _map(await api.post('/terminal/sessions', {'device_id': deviceId, 'password': password}));
        final id = m['session_id'];
        final ticket = m['ticket'];
        if (id is! String || ticket is! String || id.isEmpty || ticket.isEmpty) {
          throw ChannelRefusal('The server did not open a terminal.');
        }
        return TerminalOpened(sessionId: id, ticket: ticket);
      });

  @override
  Future<void> close(String sessionId) => _guard(() async {
        await api.delete('/terminal/sessions/$sessionId');
      });

  @override
  Uri streamUri(String sessionId, String ticket, int cols, int rows) {
    final http = Uri.parse(api.baseUrl);
    final base = http.replace(scheme: http.scheme == 'https' ? 'wss' : 'ws');
    final prefix = api.apiPrefix.startsWith('/') ? api.apiPrefix : '/${api.apiPrefix}';
    final root = base.path.endsWith('/') ? base.path.substring(0, base.path.length - 1) : base.path;
    return base.replace(
        path: '$root$prefix/terminal/$sessionId/stream', queryParameters: {'ticket': ticket, 'cols': '$cols', 'rows': '$rows'});
  }

  @override
  Future<bool> access(String deviceId) =>
      _guard(() async => _map(await api.get('/devices/$deviceId/terminal-access'))['allow_terminal'] == true);

  @override
  Future<bool> setAccess(String deviceId, bool allow) =>
      _guard(() async => _map(await api.put('/devices/$deviceId/terminal-access', {'allow_terminal': allow}))['allow_terminal'] == true);
}
