import 'package:flutter/foundation.dart';

/// Error code of a call that uses a parameter the capability lists as `unsupported` (PAI-ORCH-034 4.7).
const String kUnsupportedParameter = 'unsupported_parameter';

@immutable
class PluginCapability {
  final String id;
  final String description;
  final bool requireConfirmation;
  final String? confirmationReason;
  final String? risk;
  final List<String> permissions;
  final Map<String, dynamic> parameters;

  /// Parameters of the capability's shared contract this plugin does NOT accept (manifest `unsupported`, schemaVersion
  /// 4). A call that uses one is refused with [kUnsupportedParameter] instead of running without it.
  final List<String> unsupported;

  const PluginCapability({
    required this.id,
    this.description = '',
    this.requireConfirmation = false,
    this.confirmationReason,
    this.risk,
    this.permissions = const [],
    this.parameters = const {},
    this.unsupported = const [],
  });

  /// The parameters of [params] this plugin declares it does not accept, sorted.
  List<String> unsupportedIn(Map<String, dynamic> params) => (params.keys.where(unsupported.contains).toList()..sort());

  /// The failure a call gets when it uses [names] (the shape every plugin failure has).
  Map<String, dynamic> unsupportedFailure(String pluginId, List<String> names) => {
    'ok': false,
    'error': kUnsupportedParameter,
    'message': '$id on this device ($pluginId) does not support: ${names.join(', ')}.',
    'hint': 'Leave these parameters out, or run the step on a device whose plugin supports them.',
    'unsupported': names,
  };

  /// JSON Schema properties defining this capability's parameters.
  Map<String, dynamic> get properties {
    final rawProperties = parameters['properties'];

    if (rawProperties is! Map) {
      return const {};
    }

    return Map<String, dynamic>.from(rawProperties);
  }

  factory PluginCapability.fromJson(Map<String, dynamic> json) {
    final rawPermissions = json['permissions'];
    final rawParameters = json['parameters'];
    final rawUnsupported = json['unsupported'];

    return PluginCapability(
      // A device record's own capabilities (DeviceCapability on the server) call it `name`.
      id: json['id']?.toString() ?? json['name']?.toString() ?? '',
      description: json['description']?.toString() ?? '',
      requireConfirmation: json['requireConfirmation'] == true || json['require_confirmation'] == true,
      confirmationReason: json['confirmationReason']?.toString() ?? json['confirmation_reason']?.toString(),
      risk: json['risk']?.toString(),
      permissions: rawPermissions is List ? rawPermissions.map((e) => e.toString()).toList() : const [],
      parameters: rawParameters is Map ? Map<String, dynamic>.from(rawParameters) : const {},
      unsupported: rawUnsupported is List ? rawUnsupported.map((e) => e.toString()).toList() : const [],
    );
  }

  Map<String, dynamic> toJson() => {
    'id': id,
    'description': description,
    'requireConfirmation': requireConfirmation,
    if (confirmationReason != null) 'confirmationReason': confirmationReason,
    if (risk != null) 'risk': risk,
    'permissions': permissions,
    'parameters': parameters,
    if (unsupported.isNotEmpty) 'unsupported': unsupported,
  };
}
