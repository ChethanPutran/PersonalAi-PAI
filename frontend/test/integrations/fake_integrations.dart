import 'package:pai_mobile/integrations/integration.dart';
import 'package:pai_mobile/integrations/integrations_api.dart';

/// GitHub (needs a token; only "good" works) and Hugging Face (needs nothing), kept in memory.
class FakeIntegrations implements IntegrationsApi {
  FakeIntegrations({bool connected = false, bool needsReconnect = false}) {
    if (connected) _connected['github'] = needsReconnect ? IntegrationStatus.needsReconnect : IntegrationStatus.active;
  }

  final _connected = <String, IntegrationStatus>{};
  final _off = <String>{};
  final calls = <String>[];

  /// Thrown by the next [list] calls.
  Object? failure;

  static const _tools = [
    ('list_issues', ToolEffect.read, 'Lists the issues of a repository.'),
    ('create_issue', ToolEffect.write, 'Opens a new issue in a repository.'),
  ];

  IntegrationConnection? _connection(String id, String account) {
    final status = _connected[id];
    if (status == null) return null;
    return IntegrationConnection(
      id: id == 'github' ? 'c1' : 'c2',
      status: status,
      account: account,
      toolsOn: _tools.length - _off.length,
      toolsTotal: _tools.length,
    );
  }

  @override
  Future<List<Integration>> list() async {
    if (failure != null) throw failure!;
    return [
      Integration(
        id: 'github',
        name: 'GitHub',
        auth: IntegrationAuth.token,
        description: 'Your repositories, issues and pull requests.',
        tokenHelp: 'Make a read-only token at GitHub.',
        connection: _connection('github', 'ana-dev'),
      ),
      Integration(
        id: 'huggingface',
        name: 'Hugging Face',
        auth: IntegrationAuth.none,
        description: 'Public models, datasets and papers.',
        connection: _connection('huggingface', ''),
      ),
    ];
  }

  void _check(String? token) {
    if (token == 'bad') throw const IntegrationRefusedException('GitHub did not accept the token.');
  }

  @override
  Future<void> connect(String serviceId, {String? token}) async {
    calls.add('connect:$serviceId:$token');
    _check(token);
    _connected[serviceId] = IntegrationStatus.active;
  }

  @override
  Future<void> replaceToken(String connectionId, String token) async {
    calls.add('token:$token');
    _check(token);
    _connected['github'] = IntegrationStatus.active;
  }

  @override
  Future<List<IntegrationTool>> tools(String connectionId) async => [
    for (final (name, effect, description) in _tools)
      IntegrationTool(name: name, effect: effect, enabled: !_off.contains(name), description: description),
  ];

  @override
  Future<void> setToolEnabled(String connectionId, String tool, {required bool enabled}) async {
    calls.add('tool:$tool:$enabled');
    enabled ? _off.remove(tool) : _off.add(tool);
  }

  @override
  Future<void> disconnect(String connectionId) async {
    calls.add('disconnect:$connectionId');
    _connected.remove('github');
  }
}
