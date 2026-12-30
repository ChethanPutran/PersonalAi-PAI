// lib/core/pai_links.dart
//
// "Open this item": a search result or a notification asks the screen that shows the item to open it (design
// PAI-FE-011 phase 7c). The app switches to the right tab and leaves one pending link here; the screen takes it when it
// can (now, or once its list has loaded) and opens the task, approval, note, file or device. A link nobody takes is
// replaced by the next one; nothing runs or is approved by a link.
import 'package:flutter/foundation.dart';

/// What a link opens. A [setting] link's id names a Settings section ([PaiSettingLink]).
enum PaiLinkKind { task, approval, note, document, device, setting }

/// The Settings sections another screen can open with a [PaiLinkKind.setting] link.
abstract final class PaiSettingLink {
  /// The cloud server section ("Start a cloud server" on Devices).
  static const cloudServer = 'cloud-server';
}

/// One pending "open this item".
@immutable
class PaiLink {
  const PaiLink(this.kind, this.id);
  final PaiLinkKind kind;
  final String id;

  @override
  bool operator ==(Object other) => other is PaiLink && other.kind == kind && other.id == id;

  @override
  int get hashCode => Object.hash(kind, id);

  @override
  String toString() => 'PaiLink(${kind.name}, $id)';
}

/// The one pending link of the app.
class PaiLinks extends ChangeNotifier {
  PaiLink? _pending;

  /// The link waiting to be taken (tests and screens peek at it).
  PaiLink? get pending => _pending;

  /// Asks the screen for [link]'s kind to open it.
  void open(PaiLink link) {
    _pending = link;
    notifyListeners();
  }

  /// The pending link when it is one of [kinds] and [canOpen] says the screen has the item now; it is then removed.
  PaiLink? take(Set<PaiLinkKind> kinds, {bool Function(PaiLink link)? canOpen}) {
    final link = _pending;
    if (link == null || !kinds.contains(link.kind)) return null;
    if (canOpen != null && !canOpen(link)) return null;
    _pending = null;
    return link;
  }
}
