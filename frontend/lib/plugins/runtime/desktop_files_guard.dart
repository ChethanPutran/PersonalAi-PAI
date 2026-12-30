// lib/plugins/runtime/desktop_files_guard.dart
//
// The owner's Files settings (allowed folders, denied folders, read-only) on the Linux desktop. The native Files plugin
// takes no settings: it only knows the folders in `PAI_FILES_ROOTS`, else a built-in list without the Desktop folder.
// Mirrors `pai_device.path_policy`: the settings are checked here before every call and the variable is set to match.
// The backend checks the same settings; the device does not trust that alone.
import '../../documents/path_jail.dart';
import 'process_env.dart';

/// Refuses a native call before it runs: the failure to return, or null to go on.
typedef InvokeGuard = Future<Map<String, dynamic>?> Function(String capability, Map<String, dynamic> parameters);

class DesktopFilesGuard {
  DesktopFilesGuard({required this.config, required this.home, void Function(String, String?)? setEnv})
    : _setEnv = setEnv ?? setProcessEnv;

  static const nativeModule = 'pai.files';
  static const rootsVariable = 'PAI_FILES_ROOTS';

  /// Every parameter that names a place on disk (`pai_device.path_policy.PATH_PARAMS`).
  static const _pathParameters = ['path', 'source', 'destination', 'outputPath', 'output_path', 'other', 'paths'];

  /// What read-only stops (`pai_device.path_policy.READ_ONLY_BLOCKED`).
  static const _writes = {
    'files.write',
    'files.delete',
    'files.move',
    'files.copy',
    'files.mkdir',
    'files.archive',
    'files.extract',
  };

  /// The plugin's effective settings on this device, or null when none were ever received.
  final Future<Map<String, dynamic>?> Function() config;
  final String? home;
  final void Function(String name, String? value) _setEnv;
  String? _applied;

  Future<Map<String, dynamic>?> check(String capability, Map<String, dynamic> parameters) async {
    final settings = await config();
    final allowed = _folders(settings?['allowedPaths']);
    final denied = _folders(settings?['deniedPaths']);
    if (settings?['readOnly'] == true && _writes.contains(capability)) {
      return _refuse('path_denied', "The Files plugin is read-only on this device, so PAI can't change files here.");
    }
    for (final value in _pathsIn(parameters)) {
      if (value is! String || value.contains('\u0000')) return _refuse('bad_parameter', 'That is not a valid path.');
      final path = PathJail.canonicalPath(_expand(value));
      if (denied.any((d) => PathJail.contains(d, path))) {
        return _refuse('path_denied', "'$value' is in a folder you told PAI never to touch on this device.");
      }
      if (allowed.isNotEmpty && !allowed.any((a) => PathJail.contains(a, path))) {
        return _refuse('path_outside_allowed_roots', "'$value' is outside the folders PAI may use on this device.");
      }
    }
    _applyRoots(allowed.isEmpty ? null : allowed.join(';'));
    return null;
  }

  /// No allowed folder = the plugin's own built-in list, as on the other devices.
  void _applyRoots(String? roots) {
    if (roots == _applied) return;
    _setEnv(rootsVariable, roots);
    _applied = roots;
  }

  static Iterable<Object?> _pathsIn(Map<String, dynamic> parameters) sync* {
    for (final key in _pathParameters) {
      final value = parameters[key];
      for (final item in value is List ? value : [value]) {
        if (item != null && item != '') yield item;
      }
    }
  }

  List<String> _folders(Object? raw) => [
    if (raw is List)
      for (final entry in raw)
        if (entry is String && entry.trim().isNotEmpty) PathJail.canonicalPath(_expand(entry.trim())),
  ];

  String _expand(String path) {
    final base = home;
    if (base == null || (path != '~' && !path.startsWith('~/'))) return path;
    return '$base${path.substring(1)}';
  }

  static Map<String, dynamic> _refuse(String code, String message) => {'ok': false, 'error': code, 'message': message};
}
