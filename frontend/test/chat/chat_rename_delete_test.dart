import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/chat/chat_status_service.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/models/chat.dart';
import 'package:pai_mobile/ui/chat/chat_screen.dart';
import 'package:pai_mobile/ui/chat/rename_chat_dialog.dart';
import 'package:pai_mobile/ui/widgets/hud/hud.dart';

import '../ui/fakes.dart';
import '../ui/golden_harness.dart';

/// Renaming and deleting conversations from the Assistant (ISS row in design_docs/ISSUES.md): the quiet chat list's
/// rows (hover / keyboard icons and a right-click menu on a desktop, a "more" menu on a phone), the header's More
/// menu, and the HUD list. Saved names are trimmed, an empty one is refused, Cancel saves nothing, and deleting the
/// open chat starts a new one.
class _Chats extends FakeChatService {
  _Chats({String? open = 'a'}) : _open = open;
  String? _open;
  final renamed = <(String, String)>[];
  final deleted = <String>[];
  final _titles = {'a': 'Largest logs', 'b': 'Photo to laptop', 'c': 'Old backups'};

  @override
  String? get sessionId => _open;
  @override
  Future<void> setSessionId(String? id) async => _open = id;
  @override
  Future<void> restoreSession() async {}
  @override
  Future<void> clearSession() async => _open = null;
  @override
  Future<void> startNewSession() async => _open = null;

  @override
  Future<List<ChatSessionSummary>> listSessions() async => [
    for (final e in _titles.entries) ChatSessionSummary(id: e.key, title: e.value, messageCount: 2),
  ];

  @override
  Future<ChatSessionDetail> loadSession(String id) async => ChatSessionDetail(
    session: ChatSessionSummary(id: id, title: _titles[id] ?? 'New chat', messageCount: 2),
    messages: [
      ChatMessage(id: 'm1', role: 'user', content: 'Which logs are largest?', createdAt: DateTime(2026, 12, 17, 9)),
      ChatMessage(id: 'm2', role: 'assistant', content: 'train.log, 1.8 GB.', createdAt: DateTime(2026, 12, 17, 9, 1)),
    ],
  );

  @override
  Future<void> renameSession(String id, String title) async {
    renamed.add((id, title));
    _titles[id] = title;
  }

  @override
  Future<void> deleteSession(String id) async {
    deleted.add(id);
    _titles.remove(id);
  }
}

class _Status extends ChatStatusService {
  _Status(ApiClient api, String sid) : super(api: api, sessionId: sid);
  @override
  Future<void> connect() async {}
  @override
  Future<bool> waitUntilConnected({Duration timeout = const Duration(seconds: 2)}) async => true;
}

const _desktop = Size(1280, 800);
const _phone = Size(390, 844);

Future<void> _settle(WidgetTester t) async {
  for (var i = 0; i < 8; i++) {
    await t.pump(const Duration(milliseconds: 60));
  }
}

Future<_Chats> _open(WidgetTester t, {required Size size, AppLook look = AppLook.quiet, String? open = 'a'}) async {
  final chats = _Chats(open: open);
  await pumpHud(
    t,
    ChatScreen(service: chats, deviceId: 'dev', statusServiceFactory: (api, sid) => _Status(api, sid)),
    size: size,
    look: look,
  );
  await _settle(t);
  return chats;
}

/// One mouse per test (adding a second one trips the mouse tracker).
TestGesture? _mouse;

Future<void> _hover(WidgetTester t, Finder f) async {
  var g = _mouse;
  if (g == null) {
    g = _mouse = await t.createGesture(kind: PointerDeviceKind.mouse);
    addTearDown(() async {
      await g!.removePointer();
      _mouse = null;
    });
    await g.addPointer(location: Offset.zero);
  }
  await g.moveTo(t.getCenter(f));
  await t.pump();
}

Future<void> _typeName(WidgetTester t, String name) async {
  await t.enterText(find.byKey(const Key('chat-rename-field')), name);
  await t.pump();
}

void main() {
  setUpAll(loadPaiFonts);
  setUp(() => HudBackground.debugFlat = true);
  tearDown(() => HudBackground.debugFlat = false);

  test('cleanChatTitle trims, refuses empty names and cuts to the server limit', () {
    expect(cleanChatTitle('  Trip plan  '), 'Trip plan');
    expect(cleanChatTitle('   '), isNull);
    expect(cleanChatTitle(''), isNull);
    expect(cleanChatTitle('x' * 300)!.length, maxChatTitleLength);
  });

  testWidgets('desktop: hovering a row shows Rename; the new name shows in the list', (t) async {
    final chats = await _open(t, size: _desktop);
    final row = find.byKey(const Key('chat-session-b'));
    await _hover(t, row);
    await t.tap(find.byKey(const Key('chat-row-rename-b')));
    await _settle(t);
    expect(find.text('Rename chat'), findsOneWidget);
    await _typeName(t, '  Trip plan  ');
    await t.tap(find.byKey(const Key('chat-rename-save')));
    await _settle(t);
    expect(chats.renamed, [('b', 'Trip plan')]);
    expect(find.text('Trip plan'), findsOneWidget);
    expect(t.takeException(), isNull);
  });

  testWidgets('desktop: Enter saves, an empty name is refused, Cancel and Esc save nothing', (t) async {
    final chats = await _open(t, size: _desktop);
    await t.tap(find.byKey(const Key('chat-more')));
    await _settle(t);
    await t.tap(find.byKey(const Key('chat-menu-rename')));
    await _settle(t);
    await _typeName(t, '   ');
    await t.tap(find.byKey(const Key('chat-rename-save')));
    await _settle(t);
    expect(find.byKey(const Key('chat-rename-error')), findsOneWidget);
    expect(chats.renamed, isEmpty);
    await t.tap(find.byKey(const Key('chat-rename-cancel')));
    await _settle(t);
    expect(find.text('Rename chat'), findsNothing);
    expect(chats.renamed, isEmpty);

    // Esc closes without saving.
    await t.tap(find.byKey(const Key('chat-more')));
    await _settle(t);
    await t.tap(find.byKey(const Key('chat-menu-rename')));
    await _settle(t);
    await _typeName(t, 'Not saved');
    await t.sendKeyEvent(LogicalKeyboardKey.escape);
    await _settle(t);
    expect(chats.renamed, isEmpty);

    // Enter saves, and the header shows the open chat's new name.
    await t.tap(find.byKey(const Key('chat-more')));
    await _settle(t);
    await t.tap(find.byKey(const Key('chat-menu-rename')));
    await _settle(t);
    await _typeName(t, 'Disk report');
    await t.testTextInput.receiveAction(TextInputAction.done);
    await _settle(t);
    expect(chats.renamed, [('a', 'Disk report')]);
    expect(find.text('Disk report'), findsWidgets);
    expect(t.takeException(), isNull);
  });

  testWidgets('desktop: deleting the open chat from its row asks first, then starts a new chat', (t) async {
    final chats = await _open(t, size: _desktop);
    await _hover(t, find.byKey(const Key('chat-session-a')));
    await t.tap(find.byKey(const Key('chat-row-delete-a')));
    await _settle(t);
    expect(find.text('Delete this chat?'), findsOneWidget);
    await t.tap(find.byKey(const Key('destructive-cancel')));
    await _settle(t);
    expect(chats.deleted, isEmpty);

    await _hover(t, find.byKey(const Key('chat-session-a')));
    await t.tap(find.byKey(const Key('chat-row-delete-a')));
    await _settle(t);
    await t.tap(find.byKey(const Key('destructive-confirm')));
    await _settle(t);
    expect(chats.deleted, ['a']);
    expect(chats.sessionId, isNull, reason: 'the open chat was deleted, so a new one starts');
    expect(find.byKey(const Key('chat-session-a')), findsNothing);
    expect(find.text('New chat'), findsWidgets);
    expect(t.takeException(), isNull);
  });

  testWidgets('desktop: a right click on a row opens Rename and Delete', (t) async {
    final chats = await _open(t, size: _desktop);
    await t.tapAt(t.getCenter(find.byKey(const Key('chat-session-c'))), buttons: kSecondaryMouseButton);
    await _settle(t);
    await t.tap(find.byKey(const Key('chat-row-menu-delete-c')));
    await _settle(t);
    await t.tap(find.byKey(const Key('destructive-confirm')));
    await _settle(t);
    expect(chats.deleted, ['c']);
    expect(chats.sessionId, 'a', reason: 'deleting another chat keeps the open one');
  });

  testWidgets('phone: a row\'s more button and the header menu rename and delete', (t) async {
    final chats = await _open(t, size: _phone);
    await t.tap(find.byKey(const Key('chat-show-chats')));
    await _settle(t);
    await t.tap(find.byKey(const Key('chat-row-more-b')));
    await _settle(t);
    await t.tap(find.byKey(const Key('chat-row-menu-rename-b')));
    await _settle(t);
    await _typeName(t, 'Photo for Sam');
    await t.tap(find.byKey(const Key('chat-rename-save')));
    await _settle(t);
    expect(chats.renamed, [('b', 'Photo for Sam')]);

    await t.tap(find.byKey(const Key('chat-more')));
    await _settle(t);
    await t.tap(find.byKey(const Key('chat-menu-delete')));
    await _settle(t);
    await t.tap(find.byKey(const Key('destructive-confirm')));
    await _settle(t);
    expect(chats.deleted, ['a']);
    expect(chats.sessionId, isNull);
    // A new chat has nothing to rename or delete: the menu is gone.
    expect(find.byKey(const Key('chat-more')), findsNothing);
    expect(t.takeException(), isNull);
  });

  testWidgets('HUD: the conversation list renames a chat', (t) async {
    final chats = await _open(t, size: _phone, look: AppLook.hud);
    final state = t.firstState<ScaffoldState>(find.byType(Scaffold));
    state.openDrawer();
    await _settle(t);
    if (find.byKey(const Key('chat-row-rename-b')).evaluate().isEmpty) {
      // The HUD list may sit in the shell's end drawer.
      state.openEndDrawer();
      await _settle(t);
    }
    await t.tap(find.byKey(const Key('chat-row-rename-b')));
    await _settle(t);
    await _typeName(t, 'Photo for Sam');
    await t.tap(find.byKey(const Key('chat-rename-save')));
    await _settle(t);
    expect(chats.renamed, [('b', 'Photo for Sam')]);
    expect(t.takeException(), isNull);
  });
}
