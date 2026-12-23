import '../core/api/api_client.dart';
import 'integration.dart';

/// Integrations are switched off on this server (`integrations.enabled`).
class IntegrationsDisabledException implements Exception {
  const IntegrationsDisabledException();
}

/// The server or the service refused, in words for the user.
class IntegrationRefusedException implements Exception {
  const IntegrationRefusedException(this.message);
  final String message;
}

/// What the Integrations screens need from the backend (a fake in tests). A token goes in and is never read back.
abstract class IntegrationsApi {
  /// Every service PAI knows, with the user's connections. Throws [IntegrationsDisabledException].
  Future<IntegrationList> list();

  /// Adds an MCP server by its address; its actions start switched off. Throws [IntegrationRefusedException].
  Future<void> addServer({required String name, required String url, String? token});

  /// Asks a server the user added what it offers now; new and changed actions are off afterwards. Throws
  /// [IntegrationRefusedException].
  Future<void> lookAgain(String connectionId);

  /// Connects a service; [token] only for one that needs it. Throws [IntegrationRefusedException].
  Future<void> connect(String serviceId, {String? token});

  /// The page to open in the browser to sign in at a service; good for a minute. Throws [IntegrationRefusedException].
  Future<Uri> signInLink(String serviceId);

  /// Gives a connection a new token. Throws [IntegrationRefusedException].
  Future<void> replaceToken(String connectionId, String token);
  Future<List<IntegrationTool>> tools(String connectionId);
  Future<void> setToolEnabled(String connectionId, String tool, {required bool enabled});
  Future<void> disconnect(String connectionId);
}

class HttpIntegrationsApi implements IntegrationsApi {
  HttpIntegrationsApi(this.api);
  final ApiClient api;

  static const _disabled = 'integrations_disabled';

  static String _path(String id, [String rest = '']) => '/integrations/${Uri.encodeComponent(id)}$rest';

  /// An error the server explained becomes one of our exceptions; anything else stays as it is.
  Future<T> _explained<T>(Future<T> Function() call) async {
    try {
      return await call();
    } on ApiException catch (e) {
      final body = e.body, detail = body is Map ? body['detail'] : null;
      if (detail is! Map) rethrow;
      if (detail['code'] == _disabled) throw const IntegrationsDisabledException();
      final message = detail['message'];
      if (message is! String) rethrow;
      throw IntegrationRefusedException(message);
    }
  }

  static List<Object?> _rows(Object? raw, String key) {
    final rows = raw is Map ? raw[key] : null;
    return rows is List ? rows : const [];
  }

  @override
  Future<IntegrationList> list() => _explained(() async {
    final raw = await api.get('/integrations');
    final services = [for (final r in _rows(raw, 'services')) ?Integration.tryParse(r)];
    return IntegrationList(services, canAdd: raw is Map && raw['can_add'] == true);
  });

  @override
  Future<void> addServer({required String name, required String url, String? token}) =>
      _explained(() async => api.post('/integrations/custom', {'name': name, 'url': url, 'token': ?token}));

  @override
  Future<void> lookAgain(String connectionId) =>
      _explained(() async => api.post(_path(connectionId, '/look-again'), {}));

  @override
  Future<void> connect(String serviceId, {String? token}) =>
      _explained(() async => api.post(_path(serviceId, '/connect'), {'token': ?token}));

  @override
  Future<Uri> signInLink(String serviceId) => _explained(() async {
    final raw = await api.post(_path(serviceId, '/sign-in'), {});
    final url = raw is Map && raw['url'] is String ? Uri.tryParse(raw['url'] as String) : null;
    if (url == null || !(url.isScheme('https') || url.isScheme('http'))) throw const FormatException('no web address');
    return url;
  });

  @override
  Future<void> replaceToken(String connectionId, String token) =>
      _explained(() async => api.put(_path(connectionId, '/token'), {'token': token}));

  @override
  Future<List<IntegrationTool>> tools(String connectionId) => _explained(() async {
    final raw = await api.get(_path(connectionId, '/tools'));
    return [for (final r in _rows(raw, 'tools')) ?IntegrationTool.tryParse(r)];
  });

  @override
  Future<void> setToolEnabled(String connectionId, String tool, {required bool enabled}) =>
      _explained(() async => api.put(_path(connectionId, '/tools/${Uri.encodeComponent(tool)}'), {'enabled': enabled}));

  @override
  Future<void> disconnect(String connectionId) => _explained(() async => api.delete(_path(connectionId)));
}
