import 'package:pai_mobile/integrations/integration.dart';
import 'package:pai_mobile/integrations/integrations_api.dart';

/// GitHub (needs a token; only "good" works), Hugging Face (needs nothing) and Notion (signs in in the browser), kept in
/// memory.
class FakeIntegrations implements IntegrationsApi {
  FakeIntegrations({bool connected = false, bool needsReconnect = false}) {
    final status = needsReconnect ? IntegrationStatus.needsReconnect : IntegrationStatus.active;
    if (connected) _connected.addAll({'github': status, 'notion': status});
  }

  final _connected = <String, IntegrationStatus>{};
  final _off = <String>{};
  final calls = <String>[];

  /// May the user add a server? "https://box.example/mcp" is the only address that answers.
  bool canAdd = false;
  bool _added = false;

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
      id: switch (id) {
        'github' => 'c1',
        'notion' => 'c3',
        _ => 'c2',
      },
      status: status,
      account: account,
      toolsOn: _tools.length - _off.length,
      toolsTotal: _tools.length,
    );
  }

  @override
  Future<IntegrationList> list() async {
    if (failure != null) throw failure!;
    return IntegrationList(canAdd: canAdd, [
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
      Integration(
        id: 'notion',
        name: 'Notion',
        auth: IntegrationAuth.oauth,
        description: 'The pages of your workspace.',
        connection: _connection('notion', 'Ana'),
      ),
      if (_added)
        const Integration(
          id: 'x_box_1',
          name: 'Box',
          auth: IntegrationAuth.none,
          description: 'A server you added, at box.example.',
          custom: true,
          connection: IntegrationConnection(id: 'c9', status: IntegrationStatus.active, toolsTotal: 1),
        ),
    ]);
  }

  @override
  Future<void> addServer({required String name, required String url, String? token}) async {
    calls.add('add:$name:$url:$token');
    if (url != 'https://box.example/mcp') throw const IntegrationRefusedException('Box cannot be reached.');
    _added = true;
  }

  @override
  Future<void> lookAgain(String connectionId) async => calls.add('look:$connectionId');

  void _check(String? token) {
    if (token == 'bad') throw const IntegrationRefusedException('GitHub did not accept the token.');
  }

  @override
  Future<void> connect(String serviceId, {String? token}) async {
    calls.add('connect:$serviceId:$token');
    _check(token);
    _connected[serviceId] = IntegrationStatus.active;
  }

  /// Thrown by the next [signInLink].
  Object? signInFailure;

  @override
  Future<Uri> signInLink(String serviceId) async {
    calls.add('sign-in:$serviceId');
    if (signInFailure != null) throw signInFailure!;
    return Uri.parse('https://pai.example/start?ticket=t1');
  }

  /// The user finished signing in, in the browser.
  void finishSignIn() => _connected['notion'] = IntegrationStatus.active;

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
