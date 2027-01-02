// lib/documents/document_opener.dart
//
// Opens a document in the device's own app for its type (PAI-FE-015). The file's bytes are written to a private
// cache folder (`<temporary directory>/pai_open/<doc id>/<name>`) and the platform is asked to open that copy:
// Android through the `pai/open_file` channel (a FileProvider content URI with read permission for the one app the
// user opens it with, Kotlin `files/FileOpener.kt`), Linux with `xdg-open`, macOS with `open`, Windows through
// url_launcher. Copies older than [DocumentOpener.keepFor] are deleted on the next open, so they do not pile up.
import 'dart:async';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:path_provider/path_provider.dart';
import 'package:url_launcher/url_launcher.dart';

import 'document_view.dart';

/// What happened when a file was handed to another app.
enum OpenOutcome {
  /// The device opened it (or is opening it).
  opened,

  /// No app on this device opens this type.
  noApp,

  /// PAI does not hand this type to other apps (it could run code), or the platform refused the copy.
  notAllowed,

  /// Opening is not possible on this platform (the web app).
  unsupported,

  /// Anything else went wrong.
  failed,
}

/// Asks the platform to open a file that is already on disk.
abstract class SystemOpener {
  Future<OpenOutcome> open(String path);
}

/// The real platforms.
class PlatformSystemOpener implements SystemOpener {
  const PlatformSystemOpener([this._channel = const MethodChannel(channelName)]);

  /// Kotlin side: `android/app/src/main/kotlin/com/example/pai_mobile/files/FileOpener.kt`.
  static const String channelName = 'pai/open_file';

  final MethodChannel _channel;

  @override
  Future<OpenOutcome> open(String path) async {
    if (kIsWeb) return OpenOutcome.unsupported;
    if (Platform.isAndroid) return _android(path);
    if (Platform.isLinux) return _command('xdg-open', path);
    if (Platform.isMacOS) return _command('open', path);
    if (Platform.isWindows) {
      return await launchUrl(Uri.file(path), mode: LaunchMode.externalApplication)
          ? OpenOutcome.opened
          : OpenOutcome.noApp;
    }
    return OpenOutcome.unsupported;
  }

  Future<OpenOutcome> _android(String path) async {
    try {
      final r = await _channel.invokeMethod<String>('open', {'path': path});
      return switch (r) {
        'opened' => OpenOutcome.opened,
        'no_app' => OpenOutcome.noApp,
        'not_allowed' => OpenOutcome.notAllowed,
        _ => OpenOutcome.failed,
      };
    } on PlatformException catch (e) {
      debugPrint('open_file: ${e.code}');
      return OpenOutcome.failed;
    } on MissingPluginException {
      return OpenOutcome.unsupported;
    }
  }

  /// `xdg-open` / `open` hand the file to the desktop's default app. Some desktops keep the command running until
  /// the app closes, so a command still running after a few seconds counts as opened.
  static Future<OpenOutcome> _command(String command, String path) async {
    final Process process;
    try {
      process = await Process.start(command, [path]);
    } on ProcessException {
      return OpenOutcome.noApp; // the desktop has no opener at all
    }
    unawaited(process.stdout.drain<void>());
    unawaited(process.stderr.drain<void>());
    final code = await process.exitCode.timeout(const Duration(seconds: 5), onTimeout: () => 0);
    // xdg-open: 0 = done, 3 = a required tool is missing, 4 = "the action failed" (usually no app for the type).
    return switch (code) {
      0 => OpenOutcome.opened,
      3 || 4 => OpenOutcome.noApp,
      _ => OpenOutcome.failed,
    };
  }
}

/// Writes a document to the private open folder and asks the [SystemOpener] to open it.
class DocumentOpener {
  DocumentOpener({
    Future<Directory> Function()? cacheRoot,
    this.system = const PlatformSystemOpener(),
    this.keepFor = const Duration(hours: 24),
    DateTime Function()? now,
  }) : _cacheRoot = cacheRoot ?? getTemporaryDirectory,
       _now = now ?? DateTime.now;

  /// The folder under the temporary directory that holds the copies (the Android FileProvider shares only it).
  static const String folderName = 'pai_open';

  final Future<Directory> Function() _cacheRoot;
  final SystemOpener system;

  /// A copy is kept this long (the other app may still be reading it), then deleted on a later open.
  final Duration keepFor;
  final DateTime Function() _now;

  /// Opens [filename] (document [docId]) with [bytes] in the device's app for its type.
  Future<OpenOutcome> open(String docId, String filename, List<int> bytes) async {
    if (kIsWeb) return OpenOutcome.unsupported;
    if (!mayOpenOutside(filename)) return OpenOutcome.notAllowed;
    final Directory root;
    try {
      root = Directory('${(await _cacheRoot()).path}${Platform.pathSeparator}$folderName');
      await sweep(root);
      final dir = Directory('${root.path}${Platform.pathSeparator}${safeFileName(docId)}');
      await dir.create(recursive: true);
      final file = File('${dir.path}${Platform.pathSeparator}${safeFileName(filename)}');
      await file.writeAsBytes(bytes, flush: true);
      return await system.open(file.path);
    } on FileSystemException catch (e) {
      debugPrint('open_file: could not write the copy: ${e.message}');
      return OpenOutcome.failed;
    }
  }

  /// Deletes the copies older than [keepFor]. Never throws: a copy in use is left for the next time.
  Future<void> sweep(Directory root) async {
    if (!await root.exists()) return;
    final cutoff = _now().subtract(keepFor);
    await for (final entry in root.list()) {
      try {
        if ((await entry.stat()).modified.isBefore(cutoff)) await entry.delete(recursive: true);
      } on FileSystemException {
        // In use or already gone: the next sweep tries again.
      }
    }
  }
}

/// [name] as one safe file name: no folders, no control characters, no leading dots, at most 120 characters with
/// the extension kept. 'file' when nothing is left.
String safeFileName(String name) {
  var s = name.split(RegExp(r'[/\\]')).last;
  s = s.replaceAll(RegExp(r'[\x00-\x1f\x7f:*?"<>|\u200b-\u200f\u202a-\u202e\u2066-\u2069]'), '_').trim();
  s = s.replaceFirst(RegExp(r'^\.+'), '');
  if (s.length > 120) {
    final ext = extensionOf(s);
    final keep = ext.isEmpty || ext.length > 10 ? '' : '.$ext';
    s = s.substring(0, 120 - keep.length) + keep;
  }
  return s.isEmpty ? 'file' : s;
}
