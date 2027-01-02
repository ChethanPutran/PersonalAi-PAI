import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/chat/chat_attachments.dart';
import 'package:pai_mobile/chat/chat_status_service.dart';
import 'package:pai_mobile/chat/chat_stream.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/documents/uploads_api.dart';
import 'package:pai_mobile/models/chat.dart';
import 'package:pai_mobile/ui/chat/chat_screen.dart';
import 'package:pai_mobile/ui/documents/documents_screen.dart' show PickedUpload;

import 'package:pai_mobile/ui/widgets/hud/hud.dart';
import '../ui/fakes.dart';
import '../ui/golden_harness.dart';

class _Uploads implements DocumentUploadsApi {
  final uploaded = <String>[];
  final deleted = <String>[];
  Completer<void>? hold;
  ApiException? fail;

  @override
  Future<UploadedDoc> upload(String filename, List<int> bytes) async {
    if (hold != null) await hold!.future;
    if (fail != null) throw fail!;
    uploaded.add(filename);
    return UploadedDoc(id: 'doc_${uploaded.length}', filename: filename, size: bytes.length, status: 'uploaded');
  }

  @override
  Future<void> delete(String id) async => deleted.add(id);

  @override
  dynamic noSuchMethod(Invocation i) => throw UnimplementedError(i.memberName.toString());
}

class _Chat extends FakeChatService {
  List<String>? sentAttachments;
  String? sentMessage;

  @override
  Stream<ChatStreamEvent> sendMessageStream({
    required String deviceId,
    required String message,
    String mode = 'text',
    String? idempotencyKey,
    List<String> attachments = const [],
    String? messageId,
    String? editMessageId,
    String? suggestionId,
    dynamic client,
  }) {
    sentAttachments = attachments;
    sentMessage = message;
    return Stream.value(
      ChatStreamDone(ChatResponse(message: 'It says hi.', status: 'completed', sessionId: 's1', tasks: const [])),
    );
  }
}

/// A chat whose reply stays open until the test closes [stream].
class _HeldChat extends FakeChatService {
  final stream = StreamController<ChatStreamEvent>();

  @override
  Stream<ChatStreamEvent> sendMessageStream({
    required String deviceId,
    required String message,
    String mode = 'text',
    String? idempotencyKey,
    List<String> attachments = const [],
    String? messageId,
    String? editMessageId,
    String? suggestionId,
    dynamic client,
  }) => stream.stream;
}

class _Status extends ChatStatusService {
  _Status(ApiClient api, String sid) : super(api: api, sessionId: sid);
  @override
  Future<void> connect() async {}
  @override
  Future<bool> waitUntilConnected({Duration timeout = const Duration(seconds: 2)}) async => true;
}

ChatStatusService _status(ApiClient api, String sid) => _Status(api, sid);

Future<void> settle(WidgetTester t) async {
  for (var i = 0; i < 6; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

void main() {
  setUpAll(loadPaiFonts);
  setUp(() => HudBackground.debugFlat = true);
  tearDown(() => HudBackground.debugFlat = false);

  group('ChatAttachmentController', () {
    test('uploads at once, tracks ready ids, and removing deletes the upload', () async {
      final up = _Uploads();
      final c = ChatAttachmentController(up);
      await c.add('a.txt', [1, 2]);
      await c.add('b.md', [3]);
      expect(c.ids, ['doc_1', 'doc_2']);
      expect(c.readyToSend, isTrue);
      await c.remove(c.items.first);
      expect(up.deleted, ['doc_1']);
      expect(c.ids, ['doc_2']);
    });

    test('a failed upload shows the server reason, blocks sending, and can be removed', () async {
      final up = _Uploads()..fail = ApiException(415, {'detail': "'.exe' files are not supported."});
      final c = ChatAttachmentController(up);
      await c.add('x.exe', [1]);
      expect(c.hasFailed, isTrue);
      expect(c.readyToSend, isFalse);
      expect(c.items.single.error, "'.exe' files are not supported.");
      await c.remove(c.items.single);
      expect(c.readyToSend, isTrue); // nothing attached is fine
      expect(up.deleted, isEmpty); // nothing was uploaded, nothing to delete
    });

    test('at most five files, and a file removed while uploading is not left behind', () async {
      final up = _Uploads();
      final c = ChatAttachmentController(up);
      for (var i = 0; i < kMaxChatAttachments; i++) {
        expect(await c.add('f$i.txt', [1]), isTrue);
      }
      expect(await c.add('one-too-many.txt', [1]), isFalse);
      final slow = _Uploads()..hold = Completer<void>();
      final c2 = ChatAttachmentController(slow);
      final pending = c2.add('slow.txt', [1]);
      await Future<void>.delayed(Duration.zero);
      expect(c2.uploading, isTrue);
      await c2.remove(c2.items.single);
      slow.hold!.complete();
      await pending;
      expect(slow.deleted, ['doc_1']);
    });

    test('sent() clears the chips and deletes the uploads (they were for the message, not for search)', () async {
      final up = _Uploads();
      final c = ChatAttachmentController(up);
      await c.add('a.txt', [1]);
      await c.sent();
      expect(c.isEmpty, isTrue);
      expect(up.deleted, ['doc_1']);
    });
  });

  test('a stored message carries only the attachment names', () {
    final m = ChatMessage.fromJson({
      'id': 'm',
      'role': 'user',
      'content': 'read it',
      'created_at': '2026-12-08T10:00:00Z',
      'attachments': [
        {'id': 'doc_1', 'name': 'plan.txt', 'truncated': false},
        'junk',
      ],
    });
    expect(m.attachments, ['plan.txt']);
    expect(
      ChatMessage.fromJson({
        'id': 'm',
        'role': 'user',
        'content': 'x',
        'created_at': '2026-12-08T10:00:00Z',
      }).attachments,
      isEmpty,
    );
  });

  testWidgets('attach, then send: the ids go with the message, the chip is shown on it, and the upload is deleted', (
    t,
  ) async {
    final up = _Uploads();
    final chat = _Chat();
    await pumpHud(
      t,
      ChatScreen(
        service: chat,
        deviceId: 'dev',
        statusServiceFactory: _status,
        uploads: up,
        pickAttachment: () async => PickedUpload('plan.txt', [1, 2, 3]),
      ),
    );
    await settle(t);
    await t.tap(find.byKey(const Key('attach-file')));
    await settle(t);
    expect(find.byKey(const Key('attachment-chips')), findsOneWidget);
    expect(find.text('plan.txt'), findsOneWidget);
    await t.enterText(find.byType(TextField), 'what is in it?');
    await t.tap(find.byIcon(Icons.arrow_upward_rounded));
    await settle(t);
    expect(chat.sentAttachments, ['doc_1']);
    expect(chat.sentMessage, 'what is in it?');
    expect(find.byKey(const Key('sent-attachment-plan.txt')), findsOneWidget);
    expect(find.byKey(const Key('attachment-chips')), findsNothing);
    expect(up.deleted, ['doc_1']);
  });

  testWidgets('the chips leave the box as soon as the message is sent; the upload is deleted after the reply', (
    t,
  ) async {
    final up = _Uploads();
    final chat = _HeldChat();
    await pumpHud(
      t,
      ChatScreen(
        service: chat,
        deviceId: 'dev',
        statusServiceFactory: _status,
        uploads: up,
        pickAttachment: () async => PickedUpload('plan.txt', [1, 2, 3]),
      ),
    );
    await settle(t);
    await t.tap(find.byKey(const Key('attach-file')));
    await settle(t);
    await t.enterText(find.byType(TextField), 'what is in it?');
    await t.tap(find.byIcon(Icons.arrow_upward_rounded));
    await settle(t);
    expect(find.byKey(const Key('attachment-chips')), findsNothing, reason: 'the box is empty while PAI replies');
    expect(find.byKey(const Key('sent-attachment-plan.txt')), findsOneWidget);
    expect(up.deleted, isEmpty, reason: 'the server still reads the file during the reply');
    chat.stream.add(
      ChatStreamDone(ChatResponse(message: 'It says hi.', status: 'completed', sessionId: 's1', tasks: const [])),
    );
    await chat.stream.close();
    await settle(t);
    expect(up.deleted, ['doc_1']);
  });

  test('detach empties the box, restore puts the files back first, discard deletes the uploads', () async {
    final up = _Uploads();
    final c = ChatAttachmentController(up);
    addTearDown(c.dispose);
    await c.add('a.txt', [1]);
    final taken = c.detach();
    expect(c.isEmpty, isTrue);
    await c.add('b.txt', [2]);
    c.restore(taken);
    expect([for (final a in c.items) a.name], ['a.txt', 'b.txt']);
    await c.discard(c.detach());
    expect(up.deleted, ['doc_1', 'doc_2']);
  });

  testWidgets('without an uploads api there is no attach button', (t) async {
    await pumpHud(t, ChatScreen(service: _Chat(), deviceId: 'dev'));
    await settle(t);
    expect(find.byKey(const Key('attach-file')), findsNothing);
  });

  testWidgets('Send waits while a file is still uploading', (t) async {
    final up = _Uploads()..hold = Completer<void>();
    final chat = _Chat();
    await pumpHud(
      t,
      ChatScreen(
        service: chat,
        deviceId: 'dev',
        statusServiceFactory: _status,
        uploads: up,
        pickAttachment: () async => PickedUpload('big.txt', [1]),
      ),
    );
    await settle(t);
    await t.tap(find.byKey(const Key('attach-file')));
    await settle(t);
    await t.enterText(find.byType(TextField), 'read it');
    await t.tap(find.byIcon(Icons.arrow_upward_rounded));
    await settle(t);
    expect(chat.sentMessage, isNull); // nothing went out yet
    up.hold!.complete();
    await settle(t);
    await t.tap(find.byIcon(Icons.arrow_upward_rounded));
    await settle(t);
    expect(chat.sentAttachments, ['doc_1']);
  });
}
