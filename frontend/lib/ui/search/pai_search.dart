import '../../documents/uploads_api.dart';
import '../../models/device.dart';
import '../../notes/notes_api.dart';
import '../../tasks/task.dart';

/// What a search result is; the groups are shown in this order (Tasks, Notes, Files, Devices, app pages, then the
/// one "search files on your devices" row).
enum PaiSearchKind { task, note, file, device, page, deviceFiles }

/// One thing the search found.
class PaiSearchResult {
  const PaiSearchResult({required this.kind, required this.id, required this.title, required this.subtitle});

  final PaiSearchKind kind;

  /// The task, note, upload or device id; for a page, its index in the app's destinations; for [PaiSearchKind.deviceFiles]
  /// the words searched for.
  final String id;
  final String title;
  final String subtitle;
}

/// The app-wide search (quiet look, design PAI-FE-011): it looks through what the app already has, never a new
/// server endpoint. Tasks and devices are read from memory as they are now; notes and uploaded documents are read
/// once each time the search opens ([prepare]) and filtered here. A source that fails (the Notes plugin switched off,
/// the server unreachable) simply contributes nothing.
class PaiSearch {
  PaiSearch({
    required this.tasks,
    required this.devices,
    required this.onOpen,
    this.notes,
    this.documents,
    this.pages = const [],
    this.searchDevices = false,
  });

  /// Adds a last row that asks the Assistant to look for files on the user's devices (a normal request: planning and
  /// approvals as for anything typed). The search itself never runs a capability.
  final bool searchDevices;

  /// The tasks the app has loaded (Home's overview), newest first.
  final List<Task> Function() tasks;

  /// The user's devices.
  final List<DeviceInfo> Function() devices;

  /// Reads the user's notes; null = no Notes.
  final Future<List<NoteView>> Function()? notes;

  /// Reads the user's uploaded documents; null = no Documents.
  final Future<List<UploadedDoc>> Function()? documents;

  /// The app's pages by label ("Transfers"), so a page can still be found by name.
  final List<String> pages;

  /// Opens a result (switches to the tab that shows it).
  final void Function(PaiSearchResult result) onOpen;

  /// How many results each group shows at most.
  static const int perGroup = 5;

  List<NoteView> _notes = const [];
  List<UploadedDoc> _documents = const [];

  /// Reads notes and documents again; call when the search opens.
  Future<void> prepare() async {
    Future<List<T>> read<T>(Future<List<T>> Function()? load) async {
      if (load == null) return const [];
      try {
        return await load();
      } on Object {
        return const [];
      }
    }

    final results = await Future.wait([read(notes), read(documents)]);
    _notes = results[0].cast<NoteView>();
    _documents = results[1].cast<UploadedDoc>();
  }

  /// Everything matching [query] (case ignored, every word must appear), grouped in [PaiSearchKind] order.
  /// An empty query finds nothing.
  List<PaiSearchResult> query(String query) {
    final words = query.toLowerCase().split(RegExp(r'\s+')).where((w) => w.isNotEmpty).toList();
    if (words.isEmpty) return const [];
    bool hit(String text) {
      final t = text.toLowerCase();
      return words.every(t.contains);
    }

    final deviceList = devices();
    String? deviceName(String? id) {
      for (final d in deviceList) {
        if (d.id == id) return d.name;
      }
      return null;
    }

    final out = <PaiSearchResult>[];
    void add(Iterable<PaiSearchResult> found) => out.addAll(found.take(perGroup));

    add(
      tasks().where((t) => hit(t.title)).map((t) {
        final device = deviceName(t.deviceId);
        return PaiSearchResult(
          kind: PaiSearchKind.task,
          id: t.id,
          title: t.title,
          subtitle: [_taskState(t), ?device].join(' · '),
        );
      }),
    );
    add(
      _notes
          .where((n) => hit('${n.title} ${n.body} ${n.tags.join(' ')}'))
          .map(
            (n) => PaiSearchResult(
              kind: PaiSearchKind.note,
              id: n.id,
              title: n.title.isEmpty ? 'Untitled note' : n.title,
              subtitle: 'Note',
            ),
          ),
    );
    add(
      _documents
          .where((d) => hit(d.filename))
          .map(
            (d) => PaiSearchResult(
              kind: PaiSearchKind.file,
              id: d.id,
              title: d.filename,
              subtitle: 'Document · ${_size(d.size)}',
            ),
          ),
    );
    add(
      deviceList
          .where((d) => hit(d.name))
          .map(
            (d) => PaiSearchResult(
              kind: PaiSearchKind.device,
              id: d.id,
              title: d.name,
              subtitle: d.isCurrent ? 'This device' : (d.connected ? 'Online' : 'Offline'),
            ),
          ),
    );
    add([
      for (var i = 0; i < pages.length; i++)
        if (hit(pages[i])) PaiSearchResult(kind: PaiSearchKind.page, id: '$i', title: pages[i], subtitle: 'Go to page'),
    ]);
    if (searchDevices) {
      final words = query.trim().split(RegExp(r'\s+')).join(' ');
      out.add(
        PaiSearchResult(
          kind: PaiSearchKind.deviceFiles,
          id: words,
          title: 'Search files on your devices',
          subtitle: 'Ask PAI to look for "$words"',
        ),
      );
    }
    return out;
  }

  static String _taskState(Task t) {
    if (t.confirmation != null && t.status.isActive) return 'Waiting for approval';
    return switch (t.status) {
      TaskStatus.completed => 'Done',
      TaskStatus.failed => 'Failed',
      TaskStatus.cancelled => 'Cancelled',
      TaskStatus.paused => 'Paused',
      TaskStatus.queued => 'Queued',
      _ => t.status.isActive ? 'Running' : 'Task',
    };
  }

  static String _size(int bytes) {
    if (bytes < 1024) return '$bytes B';
    if (bytes < 1024 * 1024) return '${(bytes / 1024).round()} KB';
    return '${(bytes / (1024 * 1024)).toStringAsFixed(1)} MB';
  }
}

/// The heading of a result group.
String paiSearchGroupTitle(PaiSearchKind kind) => switch (kind) {
  PaiSearchKind.task => 'Tasks',
  PaiSearchKind.note => 'Notes',
  PaiSearchKind.file => 'Files',
  PaiSearchKind.device => 'Devices',
  PaiSearchKind.page => 'Pages',
  PaiSearchKind.deviceFiles => 'On your devices',
};
