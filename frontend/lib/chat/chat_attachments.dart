import 'package:flutter/foundation.dart';

import '../core/api/api_client.dart';
import '../documents/uploads_api.dart';

/// A file the user is attaching to the next message.
class ChatAttachment {
  ChatAttachment({required this.localId, required this.name, required this.size});
  final int localId;
  final String name;
  final int size;

  /// Server upload id once the upload finished.
  String? id;
  bool uploading = true;
  String? error;

  bool get ready => id != null && !uploading && error == null;
  bool get failed => error != null;
}

/// Attach limit: the server accepts at most 5 files per message.
const kMaxChatAttachments = 5;

/// The files waiting to go with the next message: uploads each one at once (to `POST /documents/uploads`, not
/// indexed), tracks it, and hands the ready ids to the send. Removing an attachment deletes its upload.
class ChatAttachmentController extends ChangeNotifier {
  ChatAttachmentController(this.api);
  final DocumentUploadsApi api;

  final List<ChatAttachment> items = [];
  int _next = 0;

  bool get isEmpty => items.isEmpty;
  bool get uploading => items.any((a) => a.uploading);
  bool get hasFailed => items.any((a) => a.failed);
  bool get canAddMore => items.length < kMaxChatAttachments;

  /// Everything attached is uploaded and fine: the message may be sent.
  bool get readyToSend => items.every((a) => a.ready);
  List<String> get ids => [
    for (final a in items)
      if (a.ready) a.id!,
  ];

  /// Uploads [bytes] as an attachment. Returns false (and does nothing) when the limit is reached.
  Future<bool> add(String name, List<int> bytes) async {
    if (!canAddMore) return false;
    final a = ChatAttachment(localId: _next++, name: name, size: bytes.length);
    items.add(a);
    notifyListeners();
    try {
      a.id = (await api.upload(name, bytes)).id;
    } on ApiException catch (e) {
      final b = e.body;
      final detail = b is Map ? b['detail'] : null;
      a.error = detail?.toString() ?? 'Could not upload (${e.statusCode}).';
    } catch (_) {
      a.error = 'Could not upload this file.';
    }
    a.uploading = false;
    // Removed while it was uploading: do not leave the upload behind.
    if (!items.contains(a)) {
      if (a.id != null) await _delete(a.id!);
      return true;
    }
    notifyListeners();
    return true;
  }

  Future<void> remove(ChatAttachment a) async {
    if (!items.remove(a)) return;
    notifyListeners();
    final id = a.id;
    if (id != null) await _delete(id);
  }

  /// The message is going out: the chips leave the box at once (the board's composer is empty while PAI replies).
  /// Returns them so the caller can [discard] the uploads once the reply is done, or [restore] them if sending failed.
  List<ChatAttachment> detach() {
    final taken = List<ChatAttachment>.of(items);
    items.clear();
    notifyListeners();
    return taken;
  }

  /// Puts [taken] back in front of anything attached since (sending failed; the user may try again).
  void restore(List<ChatAttachment> taken) {
    if (taken.isEmpty) return;
    final room = kMaxChatAttachments - items.length;
    items.insertAll(0, taken.take(room < 0 ? 0 : room));
    notifyListeners();
  }

  /// Deletes the uploads of [taken] (they were for one message, not for search).
  Future<void> discard(List<ChatAttachment> taken) async {
    for (final a in taken) {
      if (a.id != null) await _delete(a.id!);
    }
  }

  /// The message went out: forget the chips and delete the uploads (they were for this message, not for search).
  Future<void> sent() async {
    final toDelete = ids_();
    items.clear();
    notifyListeners();
    for (final id in toDelete) {
      await _delete(id);
    }
  }

  List<String> ids_() => [
    for (final a in items)
      if (a.id != null) a.id!,
  ];

  Future<void> _delete(String id) async {
    try {
      await api.delete(id);
    } catch (_) {
      // Best effort: a leftover upload is visible in Documents and can be deleted there.
    }
  }
}
