import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/chat/chat_status_service.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/models/chat.dart';
import 'package:pai_mobile/ui/chat/chat_compaction_status.dart';
import 'package:pai_mobile/ui/chat/chat_screen.dart';
import 'package:pai_mobile/ui/widgets/hud/hud.dart';

import '../ui/fakes.dart';
import '../ui/golden_harness.dart';

/// "Compacting earlier messages…" (PAI-MEM-008 UI status): the chat shows a quiet row while older messages are folded
/// into the session summary, a divider where the summarized part ends, and a muted line when a fold could not be saved.

const _questions = ['How big are my logs?', 'Which folder grew most this week?', 'Can you list the 3 largest files?'];
const _answers = [
  'Your logs use 1.6 GB in total.',
  'journal grew by 400 MB.',
  'syslog.1, kern.log and journal/system.journal.',
];

class _Chat extends FakeChatService {
  _Chat(this.context);
  final ChatContextState? context;

  @override
  String? get sessionId => 's1';

  @override
  Future<ChatSessionDetail> loadSession(String id) async {
    final start = DateTime(2026, 11, 23, 9, 0);
    final messages = <ChatMessage>[
      for (var i = 0; i < 6; i++)
        ChatMessage(
          id: 'm$i',
          role: i.isEven ? 'user' : 'assistant',
          content: i.isEven ? _questions[i ~/ 2] : _answers[i ~/ 2],
          createdAt: start.add(Duration(minutes: i)),
        ),
    ];
    return ChatSessionDetail(
      session: ChatSessionSummary(id: id, title: 'Logs', messageCount: messages.length),
      messages: messages,
      context: context,
    );
  }
}

class _Status extends ChatStatusService {
  _Status(ApiClient api, String sid) : super(api: api, sessionId: sid);
  static _Status? last;
  @override
  Future<void> connect() async => last = this;
  @override
  Future<bool> waitUntilConnected({Duration timeout = const Duration(seconds: 2)}) async => true;
}

String _frame(String phase, {int folded = 0, int summarized = 0, String sid = 's1'}) => jsonEncode({
  'event': 'chat.compaction',
  'compaction': {
    'session_id': sid,
    'phase': phase,
    'folded_messages': folded,
    'summarized_messages': summarized,
    'at': '2026-11-23T12:00:00Z',
  },
});

Future<void> _settle(WidgetTester t) async {
  for (var i = 0; i < 5; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

Future<void> _pump(
  WidgetTester t, {
  ChatContextState? context,
  AppLook look = AppLook.quiet,
  Size size = const Size(960, 760),
  ThemeMode mode = ThemeMode.dark,
}) async {
  await pumpHud(
    t,
    ChatScreen(service: _Chat(context), deviceId: 'dev', statusServiceFactory: (api, sid) => _Status(api, sid)),
    size: size,
    look: look,
    mode: mode,
  );
  await _settle(t);
}

final _running = find.byKey(const Key('chat-compaction-running'));
final _divider = find.byKey(const Key('chat-compaction-divider'));
final _failed = find.byKey(const Key('chat-compaction-failed'));

void main() {
  setUpAll(loadPaiFonts);
  setUp(() => HudBackground.debugFlat = true);
  tearDown(() => HudBackground.debugFlat = false);

  for (final look in [AppLook.quiet, AppLook.hud]) {
    testWidgets('a fold shows a status row, then a divider at the summarized part (${look.name})', (t) async {
      await _pump(t, look: look, context: const ChatContextState(enabled: true));
      expect(_running, findsNothing);
      expect(_divider, findsNothing);

      _Status.last!.debugHandleFrame(_frame('started'));
      await _settle(t);
      expect(_running, findsOneWidget);
      expect(find.textContaining(RegExp('compacting earlier messages', caseSensitive: false)), findsOneWidget);

      _Status.last!.debugHandleFrame(_frame('folded', folded: 2, summarized: 2));
      await _settle(t);
      expect(_running, findsNothing);
      expect(_divider, findsOneWidget);
      expect(find.textContaining(RegExp('earlier messages summarized · 2 messages', caseSensitive: false)), findsOne);
      // The divider sits right above the first message the model still reads word for word.
      final dividerY = t.getTopLeft(_divider).dy;
      expect(dividerY, lessThan(t.getTopLeft(find.textContaining(_questions[1])).dy));
      expect(dividerY, greaterThan(t.getTopLeft(find.textContaining(_answers[0])).dy));
      expect(t.takeException(), isNull);
    });

    testWidgets('a failed fold leaves a muted note, a skipped one nothing (${look.name})', (t) async {
      await _pump(t, look: look, context: const ChatContextState(enabled: true));
      _Status.last!.debugHandleFrame(_frame('started'));
      _Status.last!.debugHandleFrame(_frame('rejected'));
      await _settle(t);
      expect(_running, findsNothing);
      expect(_failed, findsOneWidget);
      expect(find.textContaining(RegExp("couldn't summarize earlier messages", caseSensitive: false)), findsOne);

      _Status.last!.debugHandleFrame(_frame('started'));
      _Status.last!.debugHandleFrame(_frame('skipped'));
      await _settle(t);
      expect(_failed, findsNothing);
      expect(_running, findsNothing);
    });
  }

  testWidgets('another chat\'s fold is ignored', (t) async {
    await _pump(t, context: const ChatContextState(enabled: true));
    _Status.last!.debugHandleFrame(_frame('started', sid: 'other'));
    await _settle(t);
    expect(_running, findsNothing);
  });

  testWidgets('the state is shown again after a reload, and the divider explains itself on tap', (t) async {
    await _pump(t, context: const ChatContextState(enabled: true, summarizedMessages: 4, historyWindow: 10));
    expect(_divider, findsOneWidget);
    expect(find.textContaining('4 messages'), findsOneWidget);
    expect(find.byKey(const Key('chat-compaction-explainer')), findsNothing);
    await t.tap(_divider);
    await _settle(t);
    expect(find.text('PAI keeps the last 10 messages word for word and a short summary of the rest.'), findsOne);
  });

  testWidgets('a fold still running on reload shows the status row', (t) async {
    await _pump(t, context: const ChatContextState(enabled: true, compacting: true));
    expect(_running, findsOneWidget);
  });

  testWidgets('a server without the context field shows nothing', (t) async {
    await _pump(t);
    expect(_running, findsNothing);
    expect(_divider, findsNothing);
    expect(_failed, findsNothing);
  });

  test('the tracker follows the steps of a fold', () {
    final tr = ChatCompactionTracker();
    tr.apply(const ChatCompaction(sessionId: 's', phase: CompactionPhase.started, summarizedMessages: 3));
    expect((tr.running, tr.failed, tr.summarizedMessages), (true, false, 0));
    tr.apply(const ChatCompaction(sessionId: 's', phase: CompactionPhase.folded, summarizedMessages: 9));
    expect((tr.running, tr.failed, tr.summarizedMessages), (false, false, 9));
    tr.apply(const ChatCompaction(sessionId: 's', phase: CompactionPhase.failed));
    expect((tr.running, tr.failed, tr.summarizedMessages), (false, true, 9));
    tr.reset();
    expect((tr.running, tr.failed, tr.summarizedMessages), (false, false, 0));
  });

  group('goldens', () {
    for (final (name, size) in [('desktop', const Size(960, 760)), ('phone', const Size(390, 844))]) {
      for (final mode in [ThemeMode.light, ThemeMode.dark]) {
        final m = mode == ThemeMode.light ? 'light' : 'dark';
        testWidgets('compacting, quiet $name $m', (t) async {
          await _pump(t, size: size, mode: mode, context: const ChatContextState(enabled: true, summarizedMessages: 4));
          _Status.last!.debugHandleFrame(_frame('started', summarized: 4));
          await _settle(t);
          await expectGolden(t, 'quiet_chat_compacting_${name}_$m');
        });
        testWidgets('compaction failed, quiet $name $m', (t) async {
          await _pump(t, size: size, mode: mode, context: const ChatContextState(enabled: true, summarizedMessages: 4));
          _Status.last!.debugHandleFrame(_frame('failed'));
          await _settle(t);
          await expectGolden(t, 'quiet_chat_compaction_failed_${name}_$m');
        });
      }
    }
  });
}
