// lib/device/linux_known_folders.dart
//
// Where the Linux desktop keeps the user's folders: home plus the XDG user folders (`user-dirs.dirs`, else the usual
// English names). Same rules as `pai_device.known_folders`, so both kinds of Linux device report alike. The home
// folder matters most: the backend cannot place a `~/Desktop` entry of the Files settings without it.
import 'dart:io';

import 'known_folders_reporter.dart';

/// XDG key -> the backend's folder name and the folder used when the file does not name one.
const Map<String, ({String name, String fallback})> _xdgFolders = {
  'XDG_DOWNLOAD_DIR': (name: 'downloads', fallback: 'Downloads'),
  'XDG_DOCUMENTS_DIR': (name: 'documents', fallback: 'Documents'),
  'XDG_PICTURES_DIR': (name: 'pictures', fallback: 'Pictures'),
  'XDG_MUSIC_DIR': (name: 'music', fallback: 'Music'),
  'XDG_VIDEOS_DIR': (name: 'videos', fallback: 'Videos'),
};

final RegExp _userDirLine = RegExp(r'^\s*(XDG_\w+_DIR)\s*=\s*"([^"]*)"');

/// This machine's folders that exist, or null when the home folder is unknown. Never throws.
Future<KnownFoldersReport?> readLinuxKnownFolders({String? home}) async {
  final base = home ?? Platform.environment['HOME'];
  if (base == null || !_usable(base)) return null;
  final declared = await _declaredFolders(base);
  final folders = <String, String>{'home': base};
  for (final entry in _xdgFolders.entries) {
    final path = declared[entry.key] ?? '$base/${entry.value.fallback}';
    if (_usable(path)) folders[entry.value.name] = path;
  }
  return KnownFoldersReport(folders: folders);
}

Future<Map<String, String>> _declaredFolders(String home) async {
  try {
    final lines = await File('$home/.config/user-dirs.dirs').readAsLines();
    return {
      for (final match in lines.map(_userDirLine.firstMatch).nonNulls)
        match.group(1)!: match.group(2)!.replaceFirst(RegExp(r'^\$HOME'), home),
    };
  } on FileSystemException {
    return const {}; // no XDG file: the usual names are used
  }
}

bool _usable(String path) =>
    path.startsWith('/') && path != '/' && !path.split('/').contains('..') && Directory(path).existsSync();
