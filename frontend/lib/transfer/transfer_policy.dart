// lib/transfer/transfer_policy.dart
//
// Which files this device may SEND or RECEIVE for a transfer. Mirrors `pai_device.transfer.handler.transfer_refusal`
// (the Python device agent) so every kind of device answers the same way:
//   * the Files plugin must be installed and enabled on the device (file sharing needs it on both ends);
//   * system folders and the usual secret folders (~/.ssh, ~/.aws ...) are never used;
//   * only the folders the user allowed in the Files plugin are used, minus its denied folders, and nothing is
//     written when it is read-only. There is NO default-folder fallback;
//   * the one exception is PAI's own storage ([appRoots]: the inbox received files go to, and on a phone the app
//     folders where a picked file is cached). Read-only still applies to those, and so does a denied folder unless it
//     only contains them (the most specific folder wins).
import '../documents/path_jail.dart';

/// What a device's Files plugin lets it touch, for showing choices (enabled, or locked with a reason).
class FolderAccess {
  const FolderAccess({
    this.allowed = const [],
    this.denied = const [],
    this.readOnly = false,
    this.filesInstalled = true,
  });
  final List<String> allowed;
  final List<String> denied;
  final bool readOnly;
  final bool filesInstalled;

  static const unknown = FolderAccess();
}

class TransferPolicy {
  TransferPolicy({
    required this.config,
    required this.filesInstalled,
    required this.isAndroid,
    required this.home,
    required this.appRoots,
    String Function(String)? canonicalize,
  }) : _canon = canonicalize ?? PathJail.canonicalPath;

  /// The Files plugin's effective settings on this device (`allowedPaths`, `deniedPaths`, `readOnly`), or null.
  final Future<Map<String, dynamic>?> Function() config;

  /// Is the Files plugin installed and enabled on this device?
  final bool Function() filesInstalled;
  final bool isAndroid;
  final String? home;

  /// PAI's own folders: the inbox for received files, on a phone also the app's storage and cache.
  final Future<List<String>> Function() appRoots;
  final String Function(String) _canon;

  static const _system = ['/etc', '/proc', '/sys', '/root', '/boot', '/dev'];
  static const _secrets = ['.ssh', '.gnupg', '.aws', '.kube', '.docker', '.config/gcloud', '.password-store'];

  static List<String> _list(Object? v) => v is List ? [for (final e in v) e.toString()] : const [];

  /// The Files plugin's defaults are written with `~` (`~/Documents`); the jail only understands absolute paths and
  /// silently drops the rest, so expand `~` against this device's home first (as the Python device agent does).
  List<String> _expand(List<String> paths) {
    final h = home;
    if (h == null || h.isEmpty) return paths;
    final base = h.endsWith('/') ? h.substring(0, h.length - 1) : h;
    return [
      for (final p in paths)
        if (p == '~') base else if (p.startsWith('~/')) '$base${p.substring(1)}' else p,
    ];
  }

  /// The folders this device allows / denies, `~` expanded, for the pickers.
  Future<FolderAccess> access() async {
    final c = await config();
    return FolderAccess(
      allowed: _expand(_list(c?['allowedPaths'])),
      denied: _expand(_list(c?['deniedPaths'])),
      readOnly: c?['readOnly'] == true,
      filesInstalled: filesInstalled(),
    );
  }

  /// Folders the picker offers at its top level (the user's home folders and PAI's own), whether allowed or not:
  /// the ones [refusal] rejects are shown locked.
  Future<List<String>> appFolders() => appRoots();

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
    if (!filesInstalled()) return filesPluginMissing;
    final c = await config();
    final allowed = _expand(_list(c?['allowedPaths']));
    final denied = _expand(_list(c?['deniedPaths']));
    if (write && c?['readOnly'] == true) return 'the Files plugin is read-only on this device';
    // Reading: PAI's own folders only matter on a phone (a picked file sits in the app cache). Writing: always.
    final own = write || isAndroid ? await appRoots() : const <String>[];
    // The most specific folder wins, as in the Files plugin: Android's default denied `/Android/data` must not shut out
    // PAI's own folder inside it, where received files go (ISS-0482). Denying that folder itself still does.
    if (denied.isNotEmpty &&
        !PathJail(allowed: ['/', ...allowed, ...own], denied: denied, canonicalize: _canon).insideCanonical(canon)) {
      return 'that folder is denied in the Files plugin on this device';
    }
    if (own.any((r) => PathJail.contains(_canon(r), canon))) return null;
    if (allowed.isEmpty) return noFoldersAllowed;
    final jail = PathJail(allowed: allowed, denied: denied, canonicalize: _canon);
    return jail.insideCanonical(canon)
        ? null
        : 'that location is not in the folders you allowed in the Files plugin on this device';
  }

  static const filesPluginMissing =
      'file sharing needs the Files plugin: install and enable it on this device first (Plugins > Files)';
  static const noFoldersAllowed =
      'no folder is allowed in the Files plugin on this device yet: add one in the Files plugin settings first';
}
