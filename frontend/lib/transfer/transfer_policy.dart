// lib/transfer/transfer_policy.dart
//
// Which files this device may SEND or RECEIVE for a transfer. Mirrors `pai_device.watch.policy.path_refusal`
// (the Python device agent) so every kind of device answers the same way:
//   * system folders and the usual secret folders (~/.ssh, ~/.aws ...) are never used;
//   * the Files plugin's allowed / denied folders and its read-only switch apply when the user set them;
//   * otherwise a conservative default: on a phone only the PAI app's own folders, on a desktop the home folder,
//     /tmp, /var/log and the usual data mounts.
import '../documents/path_jail.dart';

class TransferPolicy {
  TransferPolicy({
    required this.config,
    required this.isAndroid,
    required this.home,
    required this.appRoots,
    String Function(String)? canonicalize,
  }) : _canon = canonicalize ?? PathJail.canonicalPath;

  /// The Files plugin's effective settings on this device (`allowedPaths`, `deniedPaths`, `readOnly`), or null.
  final Future<Map<String, dynamic>?> Function() config;
  final bool isAndroid;
  final String? home;

  /// The PAI app's own storage folders (always usable on a phone).
  final Future<List<String>> Function() appRoots;
  final String Function(String) _canon;

  static const _system = ['/etc', '/proc', '/sys', '/root', '/boot', '/dev'];
  static const _secrets = ['.ssh', '.gnupg', '.aws', '.kube', '.docker', '.config/gcloud', '.password-store'];
  static const _desktopDefaults = ['/tmp', '/var/log', '/mnt', '/media', '/srv', '/data', '/workspace'];

  static List<String> _list(Object? v) => v is List ? [for (final e in v) e.toString()] : const [];

  /// null when [path] may be used (read it to send it, write it to receive into it), else why not in plain words.
  Future<String?> refusal(String path, {required bool write}) async {
    if (path.contains('\u0000') || !path.startsWith('/')) return 'the path must be absolute';
    if (path.split('/').contains('..')) return "the path must not contain '..'";
    final canon = _canon(path);
    for (final d in _system) {
      if (PathJail.contains(d, canon)) return 'files under $d are not allowed';
    }
    final h = home;
    if (h != null && h.isNotEmpty) {
      for (final s in _secrets) {
        if (PathJail.contains(_canon('$h/$s'), canon)) return 'that folder holds secrets and cannot be used';
      }
    }
    final c = await config();
    final allowed = _list(c?['allowedPaths']);
    final denied = _list(c?['deniedPaths']);
    if (write && c?['readOnly'] == true) return 'the Files plugin is read-only on this device';
    if (allowed.isNotEmpty) {
      final jail = PathJail(allowed: allowed, denied: denied, canonicalize: _canon);
      return jail.insideCanonical(canon)
          ? null
          : 'that location is not in the folders you allowed in the Files plugin on this device';
    }
    if (denied.isNotEmpty && PathJail(allowed: const ['/'], denied: denied, canonicalize: _canon).insideCanonical(canon) == false) {
      return 'that folder is denied in the Files plugin on this device';
    }
    final roots = isAndroid
        ? await appRoots()
        : [if (h != null && h.isNotEmpty) h, ..._desktopDefaults];
    if (roots.any((r) => PathJail.contains(_canon(r), canon))) return null;
    return isAndroid
        ? "this phone only shares PAI's own folders until you allow more in the Files plugin settings (and turn on All files access)"
        : 'this folder is not one of the default folders (home, /tmp, /var/log, /mnt, /srv, /data); '
            'add it to the Files plugin allowed folders on this device first';
  }
}
