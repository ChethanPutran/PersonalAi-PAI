import 'package:cross_file/cross_file.dart';

import '../ui/documents/documents_screen.dart' show PickedUpload, kUploadExtensions;

/// What came of files dropped on the chat: the ones that can be attached, and plain-words reasons for the rest.
class DropResult {
  const DropResult(this.files, this.skipped);
  final List<PickedUpload> files;
  final List<String> skipped;
}

/// Reads dropped files for attaching. Only the kinds an upload accepts are read, at most [room] of them (the free
/// slots left on the message); everything else is reported, never silently ignored.
Future<DropResult> readDropped(List<XFile> dropped, {required int room, int maxBytes = 25 * 1024 * 1024}) async {
  final files = <PickedUpload>[];
  final skipped = <String>[];
  for (final f in dropped) {
    final name = f.name;
    final dot = name.lastIndexOf('.');
    final ext = dot < 0 ? '' : name.substring(dot + 1).toLowerCase();
    if (!kUploadExtensions.contains(ext)) {
      skipped.add("$name: '.${ext.isEmpty ? '?' : ext}' files are not supported");
      continue;
    }
    if (files.length >= room) {
      skipped.add('$name: no room left (up to 5 files per message)');
      continue;
    }
    try {
      if (await f.length() > maxBytes) {
        skipped.add('$name: larger than 25 MB');
        continue;
      }
      files.add(PickedUpload(name, await f.readAsBytes()));
    } catch (_) {
      skipped.add('$name: could not be read');
    }
  }
  return DropResult(files, skipped);
}
