/// How a service wants the user to sign in.
enum IntegrationAuth {
  /// It answers anyone; the user only switches it on.
  none('none'),

  /// The user pastes a token made at the service.
  token('token'),

  /// The user signs in at the service in their browser.
  oauth('oauth'),

  /// A newer server knows a way this app does not.
  unknown('');

  const IntegrationAuth(this.wire);
  final String wire;

  static IntegrationAuth fromWire(Object? value) =>
      values.firstWhere((v) => v.wire == value && v != unknown, orElse: () => unknown);
}

/// How a connection stands.
enum IntegrationStatus {
  active('active'),

  /// The service refused the stored token.
  needsReconnect('needs_reconnect'),
  unknown('');

  const IntegrationStatus(this.wire);
  final String wire;

  static IntegrationStatus fromWire(Object? value) =>
      values.firstWhere((v) => v.wire == value && v != unknown, orElse: () => unknown);
}

/// What a tool does to the world, and the heading its group has on the manage page.
enum ToolEffect {
  read('read', 'Looks at'),
  write('write', 'Changes, after asking you'),
  outward('outward', 'Sends or shares, asks every time'),
  destructive('destructive', 'Deletes, asks every time'),

  /// A tool of a server the user added (`unknown`), or an effect this app does not know.
  unknown('', 'Not checked by PAI, always asks');

  const ToolEffect(this.wire, this.heading);
  final String wire;
  final String heading;

  static ToolEffect fromWire(Object? value) =>
      values.firstWhere((v) => v.wire == value && v != unknown, orElse: () => unknown);
}

/// The user's connection to a service.
class IntegrationConnection {
  const IntegrationConnection({
    required this.id,
    required this.status,
    this.account = '',
    this.toolsOn = 0,
    this.toolsTotal = 0,
  });

  final String id;
  final IntegrationStatus status;

  /// The account's name at the service; empty when it has none.
  final String account;
  final int toolsOn;
  final int toolsTotal;

  bool get needsReconnect => status == IntegrationStatus.needsReconnect;

  static IntegrationConnection? tryParse(Object? raw) {
    if (raw is! Map || raw['id'] is! String) return null;
    int count(Object? v) => v is int ? v : 0;
    return IntegrationConnection(
      id: raw['id'] as String,
      status: IntegrationStatus.fromWire(raw['status']),
      account: raw['account'] is String ? raw['account'] as String : '',
      toolsOn: count(raw['tools_on']),
      toolsTotal: count(raw['tools_total']),
    );
  }
}

/// A service PAI can connect to.
class Integration {
  const Integration({
    required this.id,
    required this.name,
    required this.auth,
    this.description = '',
    this.tokenHelp = '',
    this.custom = false,
    this.connection,
  });

  final String id;
  final String name;
  final IntegrationAuth auth;
  final String description;

  /// How to make the token, for a service that needs one.
  final String tokenHelp;

  /// An MCP server the user added by its address.
  final bool custom;
  final IntegrationConnection? connection;

  /// A row without an id or a name is dropped.
  static Integration? tryParse(Object? raw) {
    if (raw is! Map || raw['id'] is! String || raw['name'] is! String) return null;
    String text(Object? v) => v is String ? v : '';
    return Integration(
      id: raw['id'] as String,
      name: raw['name'] as String,
      auth: IntegrationAuth.fromWire(raw['auth']),
      description: text(raw['description']),
      tokenHelp: text(raw['token_help']),
      custom: raw['custom'] == true,
      connection: IntegrationConnection.tryParse(raw['connection']),
    );
  }
}

/// Every service the user can see, and whether they may add an MCP server of their own.
class IntegrationList {
  const IntegrationList(this.services, {this.canAdd = false});
  final List<Integration> services;
  final bool canAdd;
}

/// A service a chat request named that PAI cannot use for the user yet.
class ConnectOffer {
  const ConnectOffer({required this.id, required this.name, this.reconnect = false});
  final String id;
  final String name;

  /// It was connected before.
  final bool reconnect;

  static ConnectOffer? tryParse(Object? raw) {
    if (raw is! Map || raw['id'] is! String || raw['name'] is! String) return null;
    return ConnectOffer(id: raw['id'] as String, name: raw['name'] as String, reconnect: raw['reconnect'] == true);
  }
}

/// One thing PAI can do at a service.
class IntegrationTool {
  const IntegrationTool({required this.name, required this.effect, required this.enabled, this.description = ''});

  final String name;
  final ToolEffect effect;
  final bool enabled;
  final String description;

  /// "list_issues" or "list-issues" as people read it: "List issues".
  String get label {
    final words = name.replaceAll(RegExp('[_-]'), ' ').trim();
    return words.isEmpty ? name : words[0].toUpperCase() + words.substring(1);
  }

  static IntegrationTool? tryParse(Object? raw) {
    if (raw is! Map || raw['name'] is! String) return null;
    return IntegrationTool(
      name: raw['name'] as String,
      effect: ToolEffect.fromWire(raw['effect']),
      enabled: raw['enabled'] == true,
      description: raw['description'] is String ? raw['description'] as String : '',
    );
  }
}
