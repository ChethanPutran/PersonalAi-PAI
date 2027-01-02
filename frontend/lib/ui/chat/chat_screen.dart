import '../widgets/confirm_dialog.dart';

import 'dart:async';

import 'package:flutter/material.dart';
import 'package:pai_mobile/auth/auth_service.dart';
import 'package:pai_mobile/chat/chat_status_service.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/models/chat.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/tasks/confirmation_service.dart';
import 'package:pai_mobile/ui/plugins/permissions/approval_group_prompt.dart';
import 'package:pai_mobile/ui/plugins/permissions/confirmation_dialog.dart';
import 'package:pai_mobile/ui/plugins/permissions/quiet_approval_card.dart';
import 'package:pai_mobile/plugins/permissions/approval_group.dart';
import 'package:pai_mobile/plugins/permissions/permission_models.dart';

import 'package:uuid/uuid.dart';

import '../../chat/chat_service.dart';
import '../../learned/learned_api.dart';
import '../../suggestions/suggestion_api.dart';
import '../learned/name_questions.dart';
import '../suggestions/suggestion_offers.dart';
import '../../chat/chat_handoff.dart';
import '../../chat/chat_attachments.dart';
import '../../chat/chat_stream.dart';
import '../../chat/reply_recovery.dart';
import '../../chat/request_progress.dart';
import '../../chat/dictation.dart';
import '../../chat/dropped_files.dart';
import 'chat_compaction_status.dart';
import 'chat_drop_zone.dart';
import 'chat_quiet.dart';
import 'message_actions.dart';
import 'rename_chat_dialog.dart';

import 'package:cross_file/cross_file.dart' show XFile;

import '../../documents/uploads_api.dart';
import '../documents/documents_screen.dart' show PickedUpload, browseForDocument;
import '../../integrations/integration.dart';
import '../../integrations/integrations_api.dart';
import '../../chat/slash_commands.dart';
import '../shell/pai_shell.dart' show PaiBrandMark;
import '../theme/theme.dart';
import '../integrations/connect_offers.dart';
import '../skills/skill_checklist_card.dart';
import '../voice/voice_call_bubble.dart';
import '../voice/voice_screen.dart';
import '../widgets/hud/hud.dart';
import '../widgets/markdown/markdown.dart';
import '../widgets/pai/pai.dart';

class ChatScreen extends StatefulWidget {
  final ChatService service;
  final String deviceId;

  const ChatScreen({
    super.key,
    required this.service,
    required this.deviceId,
    this.statusServiceFactory,
    this.confirmationServiceFactory,
    this.dictation,
    this.uploads,
    this.pickAttachment = browseForDocument,
    this.handoff,
    this.devices,
    this.skillsAvailable,
    this.integrations,
    this.suggestions,
    this.learned,
  });

  /// Names PAI asks about after a repair, shown above the composer. Null hides them.
  final LearnedApi? learned;

  /// What PAI noticed and offers to do, shown above the composer. Null hides it.
  final SuggestionApi? suggestions;

  /// For the Connect button under a reply. Null hides it.
  final IntegrationsApi? integrations;

  /// Whether this server has skills switched on, for "Save as skill". Null hides it.
  final Future<bool> Function()? skillsAvailable;

  /// The user's devices, for the composer's device chip (quiet look). Null hides the chip.
  final List<DeviceInfo> Function()? devices;

  /// Speech-to-text for the mic button. Null uses the device's own recogniser; tests inject a fake.
  final Dictation? dictation;

  /// Where attached files are uploaded first (`POST /documents/uploads`). Null hides the attach button.
  final DocumentUploadsApi? uploads;

  /// Requests typed on Home, sent here through the normal path. Null when nothing hands requests over.
  final ChatHandoff? handoff;

  /// Opens the file browser for one attachment (a fake in tests).
  final Future<PickedUpload?> Function() pickAttachment;

  /// Builds the live-status service for a session. Defaults to the real WebSocket-backed one; tests inject a fake.
  final ChatStatusService Function(ApiClient api, String sessionId)? statusServiceFactory;

  /// Builds the approval service for a session. Defaults to the real WebSocket-backed one; tests inject a fake.
  final ConfirmationService Function(ApiClient api, String sessionId)? confirmationServiceFactory;

  @override
  State<ChatScreen> createState() => _ChatScreenState();
}

class _ChatScreenState extends State<ChatScreen> {
  // Nullable because ChatStatusService requires a session id, which
  // doesn't exist until startNewSession() runs (or an existing one is
  // restored). Set asynchronously in _initStatusService.
  ChatStatusService? _statusService;
  ReplyRecovery? _recovery; // of the reply being written
  ConfirmationService? _confirmationService;
  bool _asking = false; // a HUD approval dialog is open
  // Stages and tool steps of the request running now (tap the status to read them), and of each finished reply.
  RequestProgress? _progress;
  final Map<String, RequestProgress> _progressByMessage = {};
  final Map<String, List<ConnectOffer>> _offersByMessage = {}; // services the request named that could be connected
  AuthService? _authListener; // holds the dispose handle

  final controller = TextEditingController();
  final _inputFocus = FocusNode();
  late final Dictation _dictation = widget.dictation ?? SpeechDictation();
  bool _dictating = false;
  String _dictationBase = '';
  ChatAttachmentController? _attachments;
  ChatMessage? _editing; // the sent message being edited: sending replaces it and everything after it
  String _draftBeforeEdit = '';
  List<SlashCommand> _commands = kLocalSlashCommands;
  int _commandSel = 0;
  final scrollController = ScrollController();

  /// Stops the reply being written (set while a turn streams; null otherwise).
  VoidCallback? _stopTurn;

  /// The Stop button: drops the reply stream; the server stops the request when its connection closes.
  void _stop() => _stopTurn?.call();

  /// The composer's mic: dictation into the box where the device can recognise speech, else the voice conversation.
  void _speak() => _dictation.supported ? _toggleDictation() : _openVoice();
  final List<ChatMessage> messages = [];

  /// Whether older messages are being (or were) folded into the session summary: a status row and a divider.
  final _compaction = ChatCompactionTracker();
  List<ChatSessionSummary> sessions = [];
  bool loading = false;

  // -------------------------------------------------------------------
  // Lifecycle
  // -------------------------------------------------------------------

  /// Back in front: what was asked while the app was away may never have reached the socket.
  late final AppLifecycleListener _lifecycle = AppLifecycleListener(
    onResume: () => unawaited(_confirmationService?.lookUp()),
  );

  @override
  void initState() {
    super.initState();
    _lifecycle; // created now, so it listens from the start
    // Load (and validate) the session before opening a WS to it.
    // If the stored id is stale, _loadSessionsAndCurrent clears it and
    // _initStatusService becomes a no-op.
    _bootstrap();
    controller.addListener(_onInputChanged);
    widget.handoff?.addListener(_onHandoff);
    final up = widget.uploads;
    if (up != null) {
      _attachments = ChatAttachmentController(up)..addListener(_onInputChanged);
    }
    unawaited(
      widget.service.listSlashCommands().then((c) {
        if (mounted) setState(() => _commands = c);
      }),
    );
  }

  void _onInputChanged() {
    if (mounted) setState(() => _commandSel = 0);
  }

  List<SlashCommand> get _shownCommands => loading ? const [] : matchSlashCommands(controller.text, _commands);

  void _pickCommand(SlashCommand c) {
    final text = slashCompletion(c);
    controller.value = TextEditingValue(
      text: text,
      selection: TextSelection.collapsed(offset: text.length),
    );
  }

  Future<void> _bootstrap() async {
    await _loadSessionsAndCurrent();
    await _initStatusService();
  }

  void _onConfirmationChanged() {
    // The quiet look asks inside the conversation (a card under the plan); "More choices…" opens the dialog.
    if (mounted && !context.design.brackets) {
      setState(() {});
      return;
    }
    final question = _questionNow;
    if (question == null) return;
    // A running voice call of this chat asks by itself, above every screen (VoiceApprovalPrompts): never two dialogs.
    final call = VoiceCallScope.maybeOf(context)?.controller;
    if (call != null && call.chatSessionId == widget.service.sessionId) return;
    // One dialog at a time: the open one closes itself when its question is over, and the next is asked then.
    if (_asking) return;
    unawaited(_ask(question));
  }

  /// The HUD dialog for the question that is shown now, then for the one that waits behind it.
  Future<void> _ask(Object question) async {
    final svc = _confirmationService!;
    _asking = true;
    if (question is PendingConfirmation) {
      await _showConfirmationDialog(question);
    } else {
      await showApprovalGroupDialog(
        context,
        changes: svc,
        current: () => svc.group == null ? null : _withDeviceNames(svc.group!),
        onAnswer: svc.answerGroup,
      );
    }
    _asking = false;
    // Closed without an answer (the back button): not asked again until something changes.
    if (mounted && _questionNow != question) _onConfirmationChanged();
  }

  /// What the user is asked about now: a step, or the id of a group.
  Object? get _questionNow => _confirmationService?.pending ?? _confirmationService?.group?.id;

  ApprovalGroup _withDeviceNames(ApprovalGroup group) => group.withRequests(_withDeviceName);

  ConfirmationRequest _withDeviceName(ConfirmationRequest request) {
    final deviceId = request.deviceId;
    if ((request.deviceName ?? '').isNotEmpty || deviceId == null) return request;
    final name = widget.devices?.call().where((d) => d.id == deviceId).firstOrNull?.name;
    return name == null ? request : request.withDeviceName(name);
  }

  /// The quiet look's approval card for the pending confirmation, or null.
  Widget? _quietApproval() {
    final svc = _confirmationService;
    final group = svc?.group;
    if (svc != null && group != null) {
      return ApprovalGroupPrompt(
        key: ValueKey('chat-approval-group-${group.id}'),
        group: _withDeviceNames(group),
        onAnswer: svc.answerGroup,
      );
    }
    final p = svc?.pending;
    if (svc == null || p == null) return null;
    final request = _withDeviceName(p.request);
    return QuietApprovalCard(
      key: ValueKey('chat-approval-${p.taskId}'),
      request: request,
      onApproveOnce: () => svc.confirmWith(request.approveOnce),
      onDeny: svc.deny,
      onMore: () => _showConfirmationDialog(p),
    );
  }

  Future<void> _showConfirmationDialog(PendingConfirmation p) async {
    final svc = _confirmationService;
    if (svc == null || !mounted) return;
    // The same approval dialog the plugin tester uses: what will run, how risky it is, and
    // (when the server allows) "once / this session / always" with parameter binding.
    final answered = Completer<void>();
    void check() {
      if (!identical(svc.pending, p) && !answered.isCompleted) answered.complete();
    }

    svc.addListener(check);
    await showConfirmationDialog(
      context,
      request: p.request,
      onConfirm: svc.confirmWith,
      onDeny: svc.deny,
      answeredElsewhere: answered.future,
    );
    svc.removeListener(check);
  }

  @override
  void dispose() {
    _lifecycle.dispose();
    _offerReload.dispose();
    _recovery?.stop();
    _authListener?.removeListener(_onAuthChanged);
    widget.handoff?.removeListener(_onHandoff);
    _statusService?.dispose();
    _compaction.dispose();
    _confirmationService?.removeListener(_onConfirmationChanged);
    _confirmationService?.dispose();
    _dictation.stop();
    scrollController.dispose();
    controller.removeListener(_onInputChanged);
    _attachments?.removeListener(_onInputChanged);
    _attachments?.dispose();
    controller.dispose();
    _inputFocus.dispose();
    super.dispose();
  }

  /// Called whenever AuthService notifies (login, restore, refresh, 401).
  /// Handles two cases:
  ///   • token became available → open the status WS
  ///   • token changed → dispose the old WS, open a new one with the
  ///     current token (WsClient.connect reads `api.authToken` at
  ///     connect time, so this is the right moment)
  Future<void> _initStatusService() async {
    final sid = widget.service.sessionId;

    // No id → nothing to subscribe to. The first sendMessage() will
    // create one, and _send() will reconnect the status service.
    if (sid == null) return;

    // Verify the session actually exists on the server before opening
    // a WS to it. This is what kills the 403 storm after a stale id
    // survives an app restart, and it fixes the 404 on load.
    try {
      await widget.service.loadSession(sid);
    } catch (e) {
      debugPrint('[ChatScreen] session $sid not on server, clearing: $e');
      await widget.service.clearSession();
      return;
    }

    await _attachLiveServices(sid);
  }

  /// (Re)creates the live-status and confirmation services for [sid] and connects them. Does NOT check that the
  /// session exists on the server: a brand-new chat attaches them BEFORE its first message creates the session.
  Future<void> _attachLiveServices(String sid) async {
    // Clean up old instances
    _statusService?.dispose();
    _confirmationService?.removeListener(_onConfirmationChanged);
    _confirmationService?.dispose();

    // Initialize fresh services with the active session ID
    _statusService =
        widget.statusServiceFactory?.call(widget.service.api, sid) ??
        ChatStatusService(api: widget.service.api, sessionId: sid);
    final status = _statusService!;
    status.compaction.addListener(() {
      final step = status.compaction.value;
      if (step != null) _compaction.apply(step);
    });

    _confirmationService =
        widget.confirmationServiceFactory?.call(widget.service.api, sid) ??
        ConfirmationService(api: widget.service.api, sessionId: sid);
    _confirmationService!.addListener(_onConfirmationChanged);

    final auth = widget.service.api.auth;
    if (auth != null) {
      // Register ONCE. The old code called addListener on every
      // reconnect, so N reconnects → N listeners → N sockets.
      if (_authListener == null) {
        _authListener = auth;
        auth.addListener(_onAuthChanged);
      }
    }

    if (auth == null || auth.token != null) {
      await _statusService!.connect();
      await _confirmationService!.connect();
    } else {
      debugPrint('[ChatScreen] token not ready; will connect on auth');
    }

    if (mounted) setState(() {});
  }

  void _onAuthChanged() {
    final auth = widget.service.api.auth;
    if (auth == null) return;

    if (auth.token == null) {
      _statusService?.dispose();
      _statusService = null;
      _confirmationService?.removeListener(_onConfirmationChanged);
      _confirmationService?.dispose();
      _confirmationService = null;
      if (mounted) setState(() {});
      return;
    }
    _statusService?.connect();
    _confirmationService?.connect();
  }

  /// Tear down the old WS, open a new one for the new session id.
  /// Called after every session change (switch or new chat).
  Future<void> _reconnectStatusService() async {
    _compaction.reset();
    _statusService?.dispose();
    _statusService = null;
    _confirmationService?.removeListener(_onConfirmationChanged);
    _confirmationService?.dispose();
    _confirmationService = null;
    if (mounted) setState(() {});
    await _initStatusService();
  }

  // -------------------------------------------------------------------
  // Data loading
  // -------------------------------------------------------------------

  Future<void> _loadSessionsAndCurrent() async {
    try {
      sessions = await widget.service.listSessions();
      final current = widget.service.sessionId;
      if (!mounted) return;
      if (current != null) {
        final detail = await widget.service.loadSession(current);
        if (!mounted) return;
        setState(
          () => messages
            ..clear()
            ..addAll(detail.messages),
        );
        _compaction.applyContext(detail.context);
        _scrollToBottom();
      }
      if (mounted) setState(() {});
    } catch (e) {
      debugPrint('[ChatScreen] loadSessions failed: $e');
      // Server says the session is gone — don't keep retrying it.
      final msg = e.toString();
      if (msg.contains('404') || msg.contains('Session not found')) {
        await widget.service.clearSession();
      }
    }
  }

  Future<void> _showSession(String id) async {
    _endEdit(restoreDraft: true);
    await widget.service.setSessionId(id);
    final detail = await widget.service.loadSession(id);
    if (!mounted) return;
    setState(() {
      messages
        ..clear()
        ..addAll(detail.messages);
    });
    await _reconnectStatusService();
    _compaction.applyContext(detail.context);
    _scrollToBottom();
  }

  Future<void> _openSession(ChatSessionSummary s) async {
    await _showSession(s.id);
    if (mounted) Navigator.of(context).pop();
  }

  Future<void> _newChat() async {
    await widget.service.startNewSession();
    if (!mounted) return;
    _endEdit(restoreDraft: true);
    setState(() => messages.clear());
    await _reconnectStatusService();
    if (mounted) Navigator.of(context).pop();
  }

  // -------------------------------------------------------------------
  // Send
  // -------------------------------------------------------------------

  /// What the composer sends: the message being edited, if any, is replaced. Everything else that sends uses [_send].
  Future<void> _submit() => _send(edited: _editing);

  Future<void> _send({ChatMessage? edited, Suggestion? offer}) async {
    // An offer is its own message: what is being typed, and its files, stay where they are.
    final attach = offer == null ? _attachments : null;
    final attached = attach != null && !attach.isEmpty;
    // Files still uploading, or one that failed (remove it), keep the message from going out half-prepared.
    if (attached && !attach.readyToSend) return;
    var text = offer?.requestText ?? controller.text.trim();
    if (text.isEmpty && attached) text = 'Please read the attached file${attach.items.length > 1 ? 's' : ''}.';
    if (text.isEmpty || loading) return;
    String? replaces;
    if (edited != null) {
      final at = messages.indexOf(edited);
      setState(() => loading = true);
      try {
        if (at >= 0) replaces = await widget.service.editTarget(messages.sublist(at));
      } catch (e) {
        if (!mounted) return;
        setState(() => loading = false); // nothing was changed: the edit stays open for another try
        ScaffoldMessenger.maybeOf(context)?.showSnackBar(SnackBar(content: Text("Couldn't send the edit: $e")));
        return;
      }
      if (!mounted) return;
      if (at >= 0) setState(() => messages.removeRange(at, messages.length));
      if (_compaction.summarizedMessages > messages.length) _compaction.reset();
    }
    if (offer == null) _endEdit(restoreDraft: false);
    final messageId = ChatService.newMessageId();
    final attachmentIds = attached ? attach.ids : const <String>[];
    final attachmentNames = attached ? [for (final a in attach.items) a.name] : const <String>[];
    final attachmentSizes = attached ? {for (final a in attach.items) a.name: a.size} : const <String, int>{};

    if (offer == null) controller.clear();
    // The files belong to this message now: off the box at once, uploads deleted after the reply.
    final sentFiles = attached ? attach.detach() : const <ChatAttachment>[];
    if (!mounted) return;
    setState(() {
      messages.add(
        ChatMessage(
          id: messageId,
          role: 'user',
          content: text,
          createdAt: PaiClock.now(),
          attachments: attachmentNames,
          attachmentSizes: attachmentSizes,
        ),
      );
      loading = true;
    });
    _scrollToBottom();

    try {
      // A new chat has no session yet. Pick its id now and open the live-status (and confirmation) sockets
      // BEFORE the first POST, so the first message gets the same stage-by-stage status as every later one.
      // The server only forwards events to sockets that are already subscribed, hence the (bounded) wait.
      if (widget.service.sessionId == null) {
        final sid = widget.service.beginClientSession();
        await _attachLiveServices(sid);
        await _statusService?.waitUntilConnected();
      }

      // The reply streams in token-by-token; `_runTurn` falls back to the
      // plain POST /chat if streaming is unavailable.
      await _runTurn(
        text,
        attachments: attachmentIds,
        messageId: messageId,
        editMessageId: replaces,
        suggestionId: offer?.id,
      );
      if (attached) await attach.discard(sentFiles); // the files were for this message: drop the uploads

      // Clear the status bubble now that the reply has arrived. The
      // service also auto-clears after ~800ms if "done" arrives before
      // the POST returns; this is the deterministic path.
      _statusService?.clear();

      if (!mounted) return;
      _scrollToBottom();

      // Refresh the session list so a new title/count shows up.
      try {
        final refreshed = await widget.service.listSessions();
        if (mounted) setState(() => sessions = refreshed);
      } catch (_) {}

      // First POST in a brand-new chat may have adopted a different
      // session id (if the client-generated one was overridden). If so,
      // move the status subscription to the new id.
      final newSid = widget.service.sessionId;
      // Reconnect if:
      //   • we don't have a service yet (first message in a new chat), OR
      //   • the session id changed (server adopted a different id).
      final currentStatusService = _statusService;
      if (newSid != null && (currentStatusService == null || newSid != currentStatusService.sessionId)) {
        await _reconnectStatusService();
      }
    } catch (e) {
      _statusService?.clear();
      if (attached) attach.restore(sentFiles); // not sent: the files go back in the box for another try
      if (!mounted) return;
      if (replaces != null) await _showWhatIsSaved(messageId, text);
      if (!mounted) return;
      setState(() {
        messages.add(
          ChatMessage(
            id: 'err-${DateTime.now().microsecondsSinceEpoch}',
            role: 'assistant',
            content: 'Error: $e',
            createdAt: PaiClock.now(),
          ),
        );
      });
      _scrollToBottom();
    } finally {
      if (mounted) setState(() => loading = false);
      if (mounted) _offerReload.value++;
      _onHandoff();
    }
  }

  final ValueNotifier<int> _offerReload = ValueNotifier(0);

  bool _takeOffer(Suggestion offer) {
    if (loading) return false;
    unawaited(_send(offer: offer));
    return true;
  }

  Widget _offers() => Column(
    mainAxisSize: MainAxisSize.min,
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      if (widget.suggestions != null)
        SuggestionOffers(api: widget.suggestions!, onAccept: _takeOffer, reload: _offerReload),
      if (widget.learned != null) NameQuestions(api: widget.learned!, reload: _offerReload),
    ],
  );

  /// After an edit that failed: the messages were taken off the screen, so show what the server really holds. The new
  /// text goes back in the composer when it was not stored.
  Future<void> _showWhatIsSaved(String messageId, String text) async {
    final sid = widget.service.sessionId;
    if (sid == null) return;
    try {
      final detail = await widget.service.loadSession(sid);
      if (!mounted) return;
      setState(
        () => messages
          ..clear()
          ..addAll(detail.messages),
      );
      _compaction.applyContext(detail.context);
      if (!messages.any((m) => m.id == messageId)) controller.text = text;
    } catch (e) {
      debugPrint('[ChatScreen] could not reload after a failed edit: $e');
    }
  }

  /// Acts on what Home handed over, once no reply is being written: opens a conversation, or sends a request.
  ///
  /// A request goes out through [_send], like anything typed here. If the composer holds a draft or attached files they
  /// must not be mixed into a request the user wrote elsewhere, so then the request is placed in the composer for review.
  void _onHandoff() {
    final handoff = widget.handoff;
    if (handoff == null || !mounted || loading) return;
    final attachDraft = handoff.takeAttach();
    if (attachDraft != null) {
      if (attachDraft.isNotEmpty) {
        final draft = controller.text.trim();
        controller.text = draft.isEmpty ? attachDraft : '$draft\n$attachDraft';
      }
      unawaited(_attachFile());
      return;
    }
    final fill = handoff.takeFill();
    if (fill != null) {
      final draft = controller.text.trim();
      controller.text = draft.isEmpty ? fill : '$draft\n$fill';
      controller.selection = TextSelection.collapsed(offset: controller.text.length);
      return;
    }
    final sessionId = handoff.takeSession();
    if (sessionId != null) {
      unawaited(_showSession(sessionId).whenComplete(_onHandoff));
      return;
    }
    final text = handoff.take();
    if (text == null) return;
    final draft = controller.text.trim();
    final hasFiles = _attachments != null && !_attachments!.isEmpty;
    if (draft.isNotEmpty || hasFiles) {
      controller.text = draft.isEmpty ? text : '$draft\n$text';
      return;
    }
    controller.text = text;
    unawaited(_send());
  }

  /// Sends [text] and renders the assistant reply as it streams in.
  ///
  /// Falls back to the non-streaming POST only when the stream failed before
  /// producing anything; both calls carry the same Idempotency-Key, so the goal
  /// can never run twice. If the stream breaks mid-reply, the partial text stays
  /// and an error note is appended (re-sending would duplicate the turn).
  Future<void> _runTurn(
    String text, {
    required String messageId,
    List<String> attachments = const [],
    String? editMessageId,
    String? suggestionId,
  }) async {
    final key = const Uuid().v4();
    final msgId = 'local-${DateTime.now().microsecondsSinceEpoch}';
    final buf = StringBuffer();
    var index = -1;
    var gotAny = false;
    var failedTurn = false;
    int? totalMs; // the server's time for the whole request (`done` / the POST reply), shown in the progress title
    final progress = _progress = RequestProgress();

    // A reply arrives as many tiny deltas. Rendering each one (rebuilding the list and re-parsing the
    // markdown, plus a scroll animation per token) makes long replies janky, so after the first token
    // (shown at once: that is the latency the user feels) updates are coalesced to ~25 per second.
    Timer? flush;
    void showAssistant(String content, {String? id, bool animate = true}) {
      if (!mounted) return;
      final msg = ChatMessage(id: id ?? msgId, role: 'assistant', content: content, createdAt: PaiClock.now());
      setState(() {
        if (index < 0) {
          messages.add(msg);
          index = messages.length - 1;
        } else {
          messages[index] = msg;
        }
      });
      _scrollToBottom(animate: animate);
    }

    void scheduleFlush() {
      if (flush != null) return;
      flush = Timer(const Duration(milliseconds: 40), () {
        flush = null;
        showAssistant(buf.toString(), animate: false);
      });
    }

    // Read through an iterator so Stop can cancel it: cancelling closes the connection, and the server then stops the
    // run (the model call and the tasks), as the web chat's Stop does.
    final events = StreamIterator(
      widget.service.sendMessageStream(
        deviceId: widget.deviceId,
        message: text,
        idempotencyKey: key,
        attachments: attachments,
        messageId: messageId,
        editMessageId: editMessageId,
        suggestionId: suggestionId,
      ),
    );
    ChatMessage? recovered;
    var lost = false;
    final sid = widget.service.sessionId;
    final recovery = _recovery = sid == null
        ? null
        : ReplyRecovery(
            load: () => widget.service.loadSession(sid),
            text: text,
            onReply: (reply) {
              recovered = reply;
              unawaited(events.cancel()); // the request is over: nothing is left to stop on the server
            },
            onGiveUp: () {
              lost = true;
              unawaited(events.cancel());
            },
          );
    var stopped = false;
    void stop() {
      stopped = true;
      unawaited(events.cancel());
    }

    // Rebuild now: the button turns into Stop while the request is still being planned, before any text arrives.
    if (mounted) setState(() => _stopTurn = stop);
    try {
      while (await events.moveNext()) {
        final ev = events.current;
        switch (ev) {
          case ChatStreamSilence():
            ev.silent ? recovery?.start() : recovery?.stop();
          case ChatStreamStatus():
            // the header comes from the status WS; this keeps the full list, each line timed by the server
            progress.note(ev.stage, ev.message, elapsedMs: ev.elapsedMs);
          case ChatStreamPlan():
            progress.plan(ev);
          case ChatStreamStep():
            progress.step(ev);
          case ChatStreamSkillRun():
            progress.skillStarted(ev.checklist);
          case ChatStreamSkillStep():
            progress.skillStep(ev.step);
          case ChatStreamSkillWaiting():
            progress.skillWaiting(ev.checkpoint);
          case ChatStreamConfirm():
            progress.confirm(ev.taskId, waiting: !ev.done);
          case ChatStreamDelta():
            final first = !gotAny;
            gotAny = true;
            buf.write(ev.delta);
            if (first) {
              showAssistant(buf.toString(), animate: false);
            } else {
              scheduleFlush();
            }
          case ChatStreamDone():
            gotAny = true;
            flush?.cancel();
            flush = null;
            totalMs = ev.response.elapsedMs;
            _offersByMessage[msgId] = ev.response.connect;
            if (ev.response.status == 'superseded') {
              // A newer message of this session replaced this one while it was still being planned: that turn answers
              // for both, so this one shows no reply of its own.
              progress.note('superseded', 'Merged into your newer message');
            } else {
              showAssistant(ev.response.message); // authoritative final text
            }
          case ChatStreamError():
            failedTurn = true;
            throw StateError(ev.message);
        }
      }
      if (!stopped && (recovered != null || lost)) {
        flush?.cancel();
        flush = null;
        showAssistant(
          recovered?.content ??
              '${buf.toString()}\n\nThe connection was lost and no answer has been saved. '
                      'Open this chat again to check.'
                  .trim(),
        );
        return;
      }
      if (stopped) {
        flush?.cancel();
        flush = null;
        showAssistant(gotAny && buf.isNotEmpty ? '${buf.toString()}\n\n_(stopped)_' : '_(stopped)_');
        return;
      }
      if (!gotAny) throw StateError('Empty stream');
    } catch (e) {
      flush?.cancel();
      flush = null;
      if (stopped) {
        // Stopped by the user: never re-send the request through the plain POST.
        showAssistant(buf.isNotEmpty ? '${buf.toString()}\n\n_(stopped)_' : '_(stopped)_');
        return;
      }
      if (gotAny) {
        showAssistant('${buf.toString()}\n\n[Connection interrupted: $e]');
        return;
      }
      debugPrint('[ChatScreen] streaming unavailable ($e); falling back to POST');
      final res = await widget.service.sendMessage(
        deviceId: widget.deviceId,
        message: text,
        idempotencyKey: key,
        attachments: attachments,
        messageId: messageId,
        editMessageId: editMessageId,
        suggestionId: suggestionId,
      );
      totalMs = res.elapsedMs;
      _offersByMessage[msgId] = res.connect;
      if (res.status != 'superseded') showAssistant(res.message);
    } finally {
      recovery?.stop();
      if (identical(_recovery, recovery)) _recovery = null;
      _stopTurn = null;
      flush?.cancel();
      progress.finish(failed: failedTurn, totalMs: totalMs);
      // After a dead connection the list stops where it was cut: it would show steps as done that may have failed.
      if (!progress.isEmpty && recovered == null && !lost) _progressByMessage[msgId] = progress;
      if (identical(_progress, progress)) _progress = null;
      if (mounted) setState(() {});
    }
  }

  Future<void> _attachFile() async {
    final attach = _attachments;
    if (attach == null || loading) return;
    if (!attach.canAddMore) {
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(const SnackBar(content: Text('You can attach up to $kMaxChatAttachments files to a message.')));
      return;
    }
    PickedUpload? f;
    try {
      f = await widget.pickAttachment();
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Could not open the file browser: $e')));
      }
      return;
    }
    if (f != null) await attach.add(f.name, f.bytes);
  }

  /// Files dropped on the chat: attach what an upload accepts, and say why anything else was left out.
  Future<void> _attachDropped(List<XFile> dropped) async {
    final attach = _attachments;
    if (attach == null || loading) return;
    final room = kMaxChatAttachments - attach.items.length;
    final result = await readDropped(dropped, room: room < 0 ? 0 : room);
    if (!mounted) return;
    if (result.skipped.isNotEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(result.skipped.join('\n'))));
    }
    for (final f in result.files) {
      await attach.add(f.name, f.bytes);
    }
  }

  Future<void> _openVoice() async {
    await VoiceScreen.open(context, chat: widget.service, deviceId: widget.deviceId);
    // Voice turns were stored in this chat session: pull them in.
    if (!mounted) return;
    await _loadSessionsAndCurrent();
    await _reconnectStatusService();
  }

  // -------------------------------------------------------------------
  // Scroll
  // -------------------------------------------------------------------

  bool _scrollQueued = false;

  /// One scroll per frame however many times it is asked (every streamed token asks). While a reply
  /// streams, jump instead of animating: restarting a 250 ms animation per token only adds jank.
  void _scrollToBottom({bool animate = true}) {
    if (_scrollQueued) return;
    _scrollQueued = true;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      _scrollQueued = false;
      if (!scrollController.hasClients) return;
      final end = scrollController.position.maxScrollExtent;
      if (animate) {
        scrollController.animateTo(end, duration: const Duration(milliseconds: 250), curve: Curves.easeOut);
      } else {
        scrollController.jumpTo(end);
      }
    });
  }

  // -------------------------------------------------------------------
  // Build
  // -------------------------------------------------------------------

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _buildQuiet(context);
    return HudScaffold(
      appBar: HudAppBar(
        title: 'Assistant',
        actions: [
          HudIconButton(tooltip: 'Voice conversation', icon: Icons.graphic_eq, active: true, onPressed: _openVoice),
          const SizedBox(width: 8),
        ],
      ),
      drawer: _buildDrawer(context),
      body: ChatDropZone(
        enabled: _attachments != null && !loading,
        onFiles: _attachDropped,
        child: Align(
          alignment: Alignment.topCenter,
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 860),
            child: Column(
              children: [
                Expanded(
                  child: ListenableBuilder(listenable: _compaction, builder: (c, _) => _buildMessageList(c)),
                ),
                _offers(),
                _buildInputRow(context),
              ],
            ),
          ),
        ),
      ),
    );
  }

  // -------------------------------------------------------------------
  // Quiet look (the "Assistant" and "PhoneAssistant" mockups)
  // -------------------------------------------------------------------

  /// Where the conversation list sits beside the chat instead of in a drawer.
  static const double _paneBreakpoint = 860;

  String get _currentTitle {
    final id = widget.service.sessionId;
    for (final s in sessions) {
      if (s.id == id) return s.title;
    }
    return 'New chat';
  }

  /// Opens a conversation from the list; [fromDrawer] closes the drawer it was picked in.
  Future<void> _quietOpen(ChatSessionSummary s, {required bool fromDrawer}) async {
    if (fromDrawer) Navigator.of(context).pop();
    await _showSession(s.id);
  }

  Future<void> _quietNew({bool fromDrawer = false}) async {
    if (fromDrawer) Navigator.of(context).pop();
    await widget.service.startNewSession();
    if (!mounted) return;
    setState(() => messages.clear());
    await _reconnectStatusService();
  }

  /// The open chat's summary, or null for a new chat that has no messages on the server yet.
  ChatSessionSummary? get _currentSummary {
    final id = widget.service.sessionId;
    if (id == null || messages.isEmpty) return null;
    for (final s in sessions) {
      if (s.id == id) return s;
    }
    return ChatSessionSummary(id: id, title: _currentTitle, messageCount: messages.length);
  }

  Future<void> _refreshSessions() async {
    try {
      final refreshed = await widget.service.listSessions();
      if (mounted) setState(() => sessions = refreshed);
    } catch (e) {
      debugPrint('[ChatScreen] listSessions failed: $e');
    }
  }

  void _showProblem(String text) {
    if (!mounted) return;
    ScaffoldMessenger.maybeOf(context)?.showSnackBar(SnackBar(content: Text(text)));
  }

  /// Asks for a new name for [s] and saves it; the list and the header show it at once.
  Future<void> _renameSession(ChatSessionSummary s) async {
    final title = await showRenameChatDialog(context, current: s.title);
    if (title == null || !mounted) return;
    try {
      await widget.service.renameSession(s.id, title);
    } catch (e) {
      _showProblem('Could not rename the chat: $e');
      return;
    }
    if (!mounted) return;
    setState(() {
      sessions = [
        for (final x in sessions)
          x.id == s.id
              ? ChatSessionSummary(
                  id: x.id,
                  title: title,
                  messageCount: x.messageCount,
                  lastMessageAt: x.lastMessageAt,
                  preview: x.preview,
                )
              : x,
      ];
    });
    await _refreshSessions();
  }

  /// Asks, then deletes [s]; deleting the open chat starts a new one.
  Future<void> _deleteSession(ChatSessionSummary s) async {
    if (!await confirmDestructive(
      context,
      title: 'Delete this chat?',
      message:
          '"${s.title}" will be deleted with everything PAI kept from it: messages, tasks, and what it learned about you '
          'in this chat. Anything still running in it is stopped.',
      confirmLabel: 'Delete',
    )) {
      return;
    }
    try {
      await widget.service.deleteSession(s.id);
    } catch (e) {
      _showProblem('Could not delete the chat: $e');
      return;
    }
    if (!mounted) return;
    setState(
      () => sessions = [
        for (final x in sessions)
          if (x.id != s.id) x,
      ],
    );
    if (widget.service.sessionId == s.id) {
      await widget.service.startNewSession();
      if (!mounted) return;
      setState(() => messages.clear());
      await _reconnectStatusService();
    }
    await _refreshSessions();
  }

  Widget _buildQuiet(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    return LayoutBuilder(
      builder: (context, c) {
        final wide = c.maxWidth >= _paneBreakpoint;
        final current = _currentSummary;
        Widget pane({required bool drawer}) => QuietChatsPane(
          sessions: sessions,
          currentId: widget.service.sessionId,
          now: PaiClock.now(),
          onOpen: (s) => _quietOpen(s, fromDrawer: drawer),
          onNew: () => _quietNew(fromDrawer: drawer),
          onRename: (s) {
            if (drawer) Navigator.of(context).pop();
            _renameSession(s);
          },
          onDelete: (s) {
            if (drawer) Navigator.of(context).pop();
            _deleteSession(s);
          },
          onVoice: phone
              ? () {
                  Navigator.of(context).pop();
                  _openVoice();
                }
              : null,
        );
        final conversation = Builder(
          builder: (context) => Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              if (phone)
                QuietPhoneChatHeader(
                  subtitle: _currentTitle,
                  onShowChats: () => Scaffold.of(context).openDrawer(),
                  onNew: _quietNew,
                  onRename: current == null ? null : () => _renameSession(current),
                  onDelete: current == null ? null : () => _deleteSession(current),
                )
              else
                QuietChatHeader(
                  title: _currentTitle,
                  onVoice: _openVoice,
                  onNew: _quietNew,
                  onRename: current == null ? null : () => _renameSession(current),
                  onDelete: current == null ? null : () => _deleteSession(current),
                  onShowChats: wide ? null : () => Scaffold.of(context).openDrawer(),
                ),
              Expanded(
                child: ListenableBuilder(listenable: _compaction, builder: (c, _) => _buildQuietMessages(c)),
              ),
              _offers(),
              _buildQuietComposer(context),
            ],
          ),
        );
        return Scaffold(
          backgroundColor: d.base,
          drawer: wide
              ? null
              : Drawer(
                  width: 300,
                  backgroundColor: d.sunken,
                  child: SafeArea(child: pane(drawer: true)),
                ),
          body: ChatDropZone(
            enabled: _attachments != null && !loading,
            onFiles: _attachDropped,
            child: SafeArea(
              bottom: false,
              child: wide
                  ? Row(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: [
                        SizedBox(width: 260, child: pane(drawer: false)),
                        VerticalDivider(width: 1, thickness: 1, color: d.hairline),
                        Expanded(child: conversation),
                      ],
                    )
                  : conversation,
            ),
          ),
        );
      },
    );
  }

  /// Index of the first message the model still reads word for word, when an earlier part is summarized (else null).
  int? _summarizedBoundary() {
    final n = _compaction.summarizedMessages;
    return n > 0 && n < messages.length ? n : null;
  }

  Widget _compactionDivider() =>
      ChatCompactionDivider(summarized: _compaction.summarizedMessages, historyWindow: _compaction.historyWindow);

  /// Copy, and Edit on the user's own messages; null for a message without text.
  Widget? _messageActions(ChatMessage m) {
    if (m.content.trim().isEmpty) return null;
    final mine = m.role == 'user';
    return MessageActions(text: m.content, onEdit: mine ? () => _editMessage(m) : null, alignEnd: mine);
  }

  /// Puts a sent message in the composer; a draft waits until the edit is sent or cancelled.
  void _editMessage(ChatMessage m) {
    if (_editing == null) _draftBeforeEdit = controller.text;
    setState(() => _editing = m);
    controller.text = m.content;
    controller.selection = TextSelection.collapsed(offset: controller.text.length);
    _inputFocus.requestFocus();
  }

  void _endEdit({required bool restoreDraft}) {
    if (_editing == null) return;
    setState(() => _editing = null);
    if (restoreDraft) controller.text = _draftBeforeEdit;
    _draftBeforeEdit = '';
  }

  /// The bar above the composer while a message is edited, else nothing.
  List<Widget> _editingBar() => [
    if (_editing case final edited?)
      EditingBar(hadFiles: edited.attachments.isNotEmpty, onCancel: () => _endEdit(restoreDraft: true)),
  ];

  Widget _buildQuietMessages(BuildContext context) {
    if (messages.isEmpty && !loading) return _buildQuietEmpty(context);
    final phone = paiIsPhone(context);
    final now = PaiClock.now();
    final items = <Widget>[];
    int? assistantRow;
    DateTime? lastDay;
    final summarizedUpTo = _summarizedBoundary();
    for (var i = 0; i < messages.length; i++) {
      final m = messages[i];
      final isLast = i == messages.length - 1;
      final at = m.createdAt.toLocal();
      if (i == summarizedUpTo) items.add(_compactionDivider());
      if (phone && (lastDay == null || at.day != lastDay.day || at.month != lastDay.month || at.year != lastDay.year)) {
        items.add(QuietDayStamp(chatDayLabel(at, now)));
        lastDay = at;
      }
      if (m.role == 'user') {
        items.add(QuietUserMessage(message: m, actions: _messageActions(m)));
        continue;
      }
      final streaming = loading && isLast;
      final progress = _progressByMessage[m.id] ?? (streaming ? _progress : null);
      items.add(
        QuietAssistantMessage(
          message: m,
          streaming: streaming,
          progress: progress,
          onShowSteps: progress == null ? null : () => _showProgress(progress),
          actions: streaming ? null : _messageActions(m),
          footer: _footer(m, progress),
        ),
      );
      assistantRow = items.length - 1;
    }
    // The reply has not started yet: PAI's row with what it is doing.
    if (loading && (messages.isEmpty || messages.last.role == 'user')) {
      final live = _progress ?? RequestProgress();
      items.add(QuietAssistantMessage(message: null, progress: live, onShowSteps: () => _showProgress(live)));
      assistantRow = items.length - 1;
    }
    // A pending approval sits in the newest assistant row, under its plan; with none, in a row of its own.
    final approval = _quietApproval();
    if (approval != null) {
      final row = assistantRow == null ? null : items[assistantRow];
      if (row is QuietAssistantMessage) {
        items[assistantRow!] = QuietAssistantMessage(
          message: row.message,
          streaming: row.streaming,
          progress: row.progress,
          onShowSteps: row.onShowSteps,
          approval: approval,
          footer: row.footer,
        );
      } else {
        items.add(QuietAssistantMessage(message: null, approval: approval));
      }
    }
    if (_compaction.running || _compaction.failed) items.add(ChatCompactionStatusRow(tracker: _compaction));
    final gap = phone ? 14.0 : 18.0;
    return ListView.separated(
      controller: scrollController,
      padding: phone ? const EdgeInsets.fromLTRB(16, 18, 16, 12) : const EdgeInsets.fromLTRB(32, 24, 32, 16),
      itemCount: items.length,
      separatorBuilder: (_, _) => SizedBox(height: gap),
      itemBuilder: (_, i) => Center(
        child: ConstrainedBox(constraints: const BoxConstraints(maxWidth: 680), child: items[i]),
      ),
    );
  }

  Widget _buildQuietComposer(BuildContext context) {
    final phone = paiIsPhone(context);
    final canSend = !loading && !(_attachments?.uploading ?? false);
    final hint = loading
        ? 'PAI is responding…'
        : (_attachments?.isEmpty ?? true)
        ? (messages.isEmpty ? 'Ask PAI…' : 'Reply to PAI…')
        : 'Ask about the attached files…';
    final attach = _attachments;
    final hasFiles = attach != null && !attach.isEmpty;
    final chips = hasFiles ? QuietAttachmentChips(items: attach.items, onRemove: attach.remove) : null;
    final extras = Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        ..._editingBar(),
        if (phone && chips != null) Padding(padding: const EdgeInsets.only(bottom: 8), child: chips),
        SlashCommandMenu(
          key: const Key('slash-menu'),
          commands: _shownCommands,
          selected: _commandSel,
          onPick: _pickCommand,
        ),
      ],
    );
    if (phone) {
      return SafeArea(
        top: false,
        child: Container(
          color: context.design.base,
          padding: const EdgeInsets.fromLTRB(12, 8, 12, 10),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              extras,
              QuietPhoneComposer(
                controller: controller,
                focusNode: _inputFocus,
                enabled: !loading,
                hint: loading || hasFiles ? hint : 'Message PAI',
                onSend: canSend ? _submit : null,
                onAttach: _attachments == null ? null : _attachFile,
                onDictate: _speak,
                dictating: _dictating,
                onStop: _stopTurn == null ? null : _stop,
              ),
            ],
          ),
        ),
      );
    }
    return Padding(
      padding: const EdgeInsets.fromLTRB(32, 8, 32, 20),
      child: Center(
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 680),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              extras,
              PaiComposer(
                controller: controller,
                focusNode: _inputFocus,
                fieldKey: const Key('chat-input'),
                sendKey: const Key('chat-send'),
                hint: hint,
                minLines: 1,
                onStop: _stopTurn == null ? null : _stop,
                onSubmit: () {
                  if (canSend) _submit();
                },
                header: chips,
                leading: [
                  if (_attachments != null)
                    PaiIconButton(
                      key: const Key('attach-file'),
                      glyph: PaiGlyphs.attach,
                      tooltip: 'Attach a file',
                      onPressed: loading ? null : _attachFile,
                      size: 30,
                      round: false,
                    ),
                  if (hasFiles)
                    Text(
                      '${attach.items.length} of $kMaxChatAttachments files',
                      key: const Key('attachment-count'),
                      style: TextStyle(fontSize: 12, color: context.pai.muted),
                    )
                  else if (widget.devices != null)
                    PaiDeviceChip(devices: widget.devices!),
                ],
                actions: [
                  PaiIconButton(
                    key: const Key('dictate'),
                    glyph: _dictating ? PaiGlyphs.stop : PaiGlyphs.mic,
                    tooltip: _dictating ? 'Stop dictating' : (_dictation.supported ? 'Dictate' : 'Speak'),
                    onPressed: loading ? null : _speak,
                    size: 30,
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildDrawer(BuildContext context) {
    // The old drawer had `itemCount: messages.length + ...` but read
    // `sessions[i]` — a mismatch that threw on first open. This shows
    // sessions, which is what a chat drawer should list.
    return Drawer(
      backgroundColor: context.design.brackets ? PaiColors.bg1 : context.design.base,
      shape: const RoundedRectangleBorder(),
      child: SafeArea(
        child: Column(
          children: [
            const SizedBox(height: PaiSpacing.lg),
            const PaiBrandMark(),
            const SizedBox(height: PaiSpacing.lg),
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: PaiSpacing.lg),
              child: GlowButton(
                label: 'New chat',
                icon: Icons.add,
                expanded: true,
                variant: GlowVariant.outline,
                onPressed: _newChat,
              ),
            ),
            const HudSectionHeader('Conversations'),
            Expanded(
              child: sessions.isEmpty
                  ? const HudEmptyState(
                      icon: Icons.forum_outlined,
                      title: 'No chats yet',
                      message: 'Start a conversation.',
                    )
                  : ListView.builder(
                      itemCount: sessions.length,
                      itemBuilder: (_, index) {
                        final s = sessions[index];
                        return ListTile(
                          title: Text(s.title, maxLines: 1, overflow: TextOverflow.ellipsis),
                          subtitle: Text('${s.messageCount} messages'),
                          selected: s.id == widget.service.sessionId,
                          onTap: () => _openSession(s),
                          trailing: Row(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              IconButton(
                                key: Key('chat-row-rename-${s.id}'),
                                tooltip: 'Rename',
                                icon: const Icon(Icons.edit_outlined),
                                onPressed: () => _renameSession(s),
                              ),
                              IconButton(
                                key: Key('chat-row-delete-${s.id}'),
                                tooltip: 'Delete',
                                icon: const Icon(Icons.delete_outline),
                                onPressed: () => _deleteSession(s),
                              ),
                            ],
                          ),
                        );
                      },
                    ),
            ),
          ],
        ),
      ),
    );
  }

  static const _suggestions = [
    'What can you do?',
    'Take a photo',
    'Remind me to call Mom at 6pm',
    'Show my recent tasks',
  ];

  /// Sends a chat command from a button.
  void _command(String message) {
    controller.text = message;
    unawaited(_send());
  }

  /// What can be done with the newest reply: answer the skill that waits there, or save the request as a skill.
  /// What a finished reply offers below it.
  Widget? _footer(ChatMessage message, RequestProgress? done) {
    final skill = _skillFooter(message, done), connect = _connectFooter(message);
    if (skill == null || connect == null) return skill ?? connect;
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [connect, skill]);
  }

  Widget? _connectFooter(ChatMessage message) {
    final offers = _offersByMessage[message.id] ?? const [], api = widget.integrations;
    if (api == null || offers.isEmpty) return null;
    return ConnectOffers(
      offers: offers,
      api: api,
      onConnected: (ids) {
        if (!mounted) return;
        setState(() => _offersByMessage[message.id] = [...offers.where((o) => !ids.contains(o.id))]);
      },
    );
  }

  Widget? _skillFooter(ChatMessage message, RequestProgress? done) {
    if (loading || done == null || message.id != messages.last.id) return null;
    // What is being written, and its files, would go out with the command.
    final writing = controller.text.trim().isNotEmpty || !(_attachments?.isEmpty ?? true);
    final checkpoint = done.skill?.checkpoint;
    if (checkpoint != null) {
      return SkillCheckpointBar(
        enabled: !writing,
        onContinue: () => _command('/skill continue'),
        onStop: () => _command('/skill stop'),
        onChange: checkpoint.canChange ? _writeChange : null,
      );
    }
    return done.canBecomeSkill ? _saveAsSkill(writing: writing) : null;
  }

  /// Starts the answer "change it: ..." in the message field; the user says what and sends it.
  void _writeChange() {
    const start = 'change it: ';
    controller.value = const TextEditingValue(
      text: start,
      selection: TextSelection.collapsed(offset: start.length),
    );
    _inputFocus.requestFocus();
  }

  /// "Save as skill", when the server has skills. It sends the chat command: PAI answers with the draft, and nothing is
  /// stored until the user saves it.
  Widget? _saveAsSkill({required bool writing}) {
    if (!_skillsAvailable) {
      unawaited(_lookForSkills());
      return null;
    }
    return Align(
      alignment: Alignment.centerLeft,
      child: TextButton(
        key: const Key('chat-save-skill'),
        onPressed: writing ? null : () => _command('/skill from-last'),
        child: const Text('Save as skill'),
      ),
    );
  }

  bool _skillsAvailable = false;
  bool _skillsAsked = false;

  /// Asks the server once whether skills are on.
  Future<void> _lookForSkills() async {
    final ask = widget.skillsAvailable;
    if (_skillsAsked || ask == null) return;
    _skillsAsked = true;
    final available = await ask();
    if (mounted && available) setState(() => _skillsAvailable = true);
  }

  Widget _buildMessageList(BuildContext context) {
    if (messages.isEmpty && !loading) {
      return _buildEmpty(context);
    }
    // Always reserve one slot at the bottom for the status bubble.
    // When there's no live status, the builder returns a zero-height
    // SizedBox — the slot is invisible but avoids rebuilding the
    // ListView's itemCount on every status change.
    return ListView.builder(
      controller: scrollController,
      padding: const EdgeInsets.symmetric(horizontal: PaiSpacing.lg, vertical: PaiSpacing.md),
      itemCount: messages.length + 1,
      itemBuilder: (_, i) {
        if (i == messages.length) {
          return Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              ChatCompactionStatusRow(tracker: _compaction),
              _buildStatusBubble(),
              if (_progress != null) SkillChecklistCard(progress: _progress!),
              if (_progress != null) _ProgressRows(progress: _progress!, inline: true),
            ],
          );
        }
        final m = messages[i];
        final isLast = i == messages.length - 1;
        final bubble = ChatMessageBubble(
          message: m,
          // The assistant message at the end of the list is still arriving while a turn is running.
          streaming: loading && isLast && m.role != 'user',
        );
        final actions = loading && isLast && m.role != 'user' ? null : _messageActions(m);
        final done = _progressByMessage[m.id];
        final divider = i == _summarizedBoundary() ? _compactionDivider() : null;
        final footer = _footer(m, done);
        if (done == null && divider == null && footer == null && actions == null) return bubble;
        return Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            ?divider,
            if (done != null) _StatusLine.progress(done, onTap: () => _showProgress(done)),
            if (done != null) SkillChecklistCard(progress: done),
            if (done != null) _ProgressRows(progress: done, inline: true),
            bubble,
            ?actions,
            ?footer,
          ],
        );
      },
    );
  }

  Widget _buildEmpty(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    if (!context.design.brackets) return _buildQuietEmpty(context);
    return Center(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(PaiSpacing.xl),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            const ArcReactorOrb(state: OrbState.idle, size: 132),
            const SizedBox(height: PaiSpacing.lg),
            Text(
              'HOW CAN I HELP?',
              style: Theme.of(context).textTheme.titleLarge?.copyWith(color: scheme.primary, letterSpacing: 4),
            ),
            const SizedBox(height: PaiSpacing.xs),
            Text(
              'Type a request, or tap the waveform to talk.',
              style: Theme.of(context).textTheme.bodyMedium?.copyWith(color: scheme.onSurfaceVariant),
            ),
            const SizedBox(height: PaiSpacing.xl),
            Wrap(
              alignment: WrapAlignment.center,
              spacing: PaiSpacing.sm,
              runSpacing: PaiSpacing.sm,
              children: [
                for (final text in _suggestions)
                  ActionChip(
                    label: Text(text),
                    avatar: Icon(Icons.north_east, size: 14, color: scheme.primary),
                    onPressed: () => setState(() => controller.text = text),
                  ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  /// Quiet look: a small orb, a plain question, and suggestions to start from; entering in a short stagger.
  Widget _buildQuietEmpty(BuildContext context) {
    final text = Theme.of(context).textTheme;
    return Center(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(PaiSpacing.xl),
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 560),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              const FadeSlideIn(child: ArcReactorOrb(state: OrbState.idle, size: 72)),
              const SizedBox(height: PaiSpacing.lg),
              FadeSlideIn(index: 1, child: Text('How can I help?', style: text.headlineMedium)),
              const SizedBox(height: PaiSpacing.sm),
              FadeSlideIn(
                index: 2,
                child: Text(
                  'Type a request, or tap the waveform to talk.',
                  textAlign: TextAlign.center,
                  style: text.bodyLarge?.copyWith(color: context.pai.muted),
                ),
              ),
              const SizedBox(height: PaiSpacing.xl),
              FadeSlideIn(
                index: 3,
                child: Wrap(
                  alignment: WrapAlignment.center,
                  spacing: PaiSpacing.sm,
                  runSpacing: 0, // each chip already has a padded (48 px) tap target
                  children: [
                    for (final s in _suggestions)
                      ActionChip(
                        label: Text(s),
                        avatar: Icon(Icons.auto_awesome_outlined, size: 16, color: context.design.accent),
                        onPressed: () => setState(() => controller.text = s),
                      ),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  VoidCallback? _progressTap() {
    final p = _progress;
    return p == null ? null : () => _showProgress(p);
  }

  /// The sequence of stages and tool steps of one request, live while it runs.
  void _showProgress(RequestProgress p) {
    showModalBottomSheet<void>(
      useRootNavigator: true,
      context: context,
      showDragHandle: true,
      isScrollControlled: true,
      builder: (_) => _ProgressSheet(progress: p),
    );
  }

  Widget _buildStatusBubble() {
    final svc = _statusService;

    // No WS yet (first message in a new chat) — use the POST loading
    // flag as a coarse "Working…" indicator. Coarser than the WS's
    // stage-by-stage updates, but better than nothing.
    if (svc == null) {
      if (!loading) return const SizedBox.shrink();
      // Once the assistant's text is arriving, its blinking cursor says "working".
      if (messages.isNotEmpty && messages.last.role != 'user') return const SizedBox.shrink();
      return _StatusLine(message: 'Working…', onTap: _progressTap());
    }

    // WS is live — show real status events.
    return ListenableBuilder(
      listenable: svc,
      builder: (_, _) {
        final status = svc.current;
        if (status == null || status.isTerminal) {
          // The request is out but the first stage has not arrived yet: say so instead of showing nothing.
          final waitingForFirstStage = status == null && loading && (messages.isEmpty || messages.last.role == 'user');
          return waitingForFirstStage
              ? _StatusLine(message: 'Working…', onTap: _progressTap())
              : const SizedBox.shrink();
        }
        return _StatusLine(message: status.message, failure: status.isFailure, onTap: _progressTap());
      },
    );
  }

  /// Mic button: words appear after whatever was typed, live. Never sends by itself.
  Future<void> _toggleDictation() async {
    if (_dictating) {
      await _dictation.stop();
      if (mounted) setState(() => _dictating = false);
      return;
    }
    if (!await _dictation.init()) {
      if (!mounted) return;
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(SnackBar(content: Text(_dictation.lastError ?? 'Dictation is not available.')));
      return;
    }
    _dictationBase = controller.text.isEmpty || controller.text.endsWith(' ') ? controller.text : '${controller.text} ';
    setState(() => _dictating = true);
    await _dictation.start(
      onText: (words, _) {
        if (!mounted) return;
        final text = _dictationBase + words;
        controller.value = TextEditingValue(
          text: text,
          selection: TextSelection.collapsed(offset: text.length),
        );
      },
      onDone: () {
        if (mounted) setState(() => _dictating = false);
      },
    );
  }

  Widget _buildInputRow(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    // `loading` is the only gate — the status service is informational.
    // Blocking send on `statusService.isWorking` would race: the first
    // "planning" event arrives *after* the POST starts.
    final design = context.design;
    final quiet = !design.brackets;
    // Quiet: the field sits borderless inside one raised, rounded surface with its buttons (like Home's composer).
    final InputDecoration fieldDecoration = quiet
        ? InputDecoration(
            hintText: loading ? 'PAI is responding…' : 'Ask PAI…',
            hintStyle: Theme.of(context).textTheme.bodyLarge?.copyWith(color: context.pai.faint),
            filled: false,
            border: InputBorder.none,
            enabledBorder: InputBorder.none,
            focusedBorder: InputBorder.none,
            disabledBorder: InputBorder.none,
            contentPadding: const EdgeInsets.symmetric(horizontal: PaiSpacing.sm, vertical: 14),
          )
        : InputDecoration(
            hintText: loading ? 'PAI is responding…' : 'Ask PAI…',
            prefixIcon: Icon(Icons.chevron_right, color: scheme.primary),
          );
    return SafeArea(
      top: false,
      child: Container(
        padding: quiet
            ? const EdgeInsets.fromLTRB(PaiSpacing.lg, PaiSpacing.xs, PaiSpacing.lg, PaiSpacing.md)
            : const EdgeInsets.fromLTRB(PaiSpacing.lg, PaiSpacing.sm, PaiSpacing.sm, PaiSpacing.md),
        decoration: quiet
            ? null
            : BoxDecoration(
                border: Border(top: BorderSide(color: PaiColors.border.withValues(alpha: 0.5))),
              ),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            ..._editingBar(),
            if (_attachments != null && !_attachments!.isEmpty)
              AttachmentChips(
                key: const Key('attachment-chips'),
                items: _attachments!.items,
                onRemove: (a) => _attachments!.remove(a),
              ),
            SlashCommandMenu(
              key: const Key('slash-menu'),
              commands: _shownCommands,
              selected: _commandSel,
              onPick: _pickCommand,
            ),
            _QuietInputSurface(
              enabled: quiet,
              child: Row(
                children: [
                  if (_attachments != null)
                    HudIconButton(
                      key: const Key('attach-file'),
                      tooltip: 'Attach a file',
                      icon: Icons.attach_file,
                      onPressed: loading ? null : _attachFile,
                    ),
                  Expanded(
                    child: TextField(
                      controller: controller,
                      focusNode: _inputFocus,
                      style: Theme.of(context).textTheme.bodyLarge,
                      decoration: fieldDecoration,
                      onSubmitted: (_) => _submit(),
                      enabled: !loading,
                    ),
                  ),
                  if (_dictation.supported) ...[
                    const SizedBox(width: PaiSpacing.sm),
                    HudIconButton(
                      key: const Key('dictate'),
                      tooltip: _dictating ? 'Stop dictating' : 'Dictate',
                      icon: _dictating ? Icons.stop_circle_outlined : Icons.mic_none,
                      active: _dictating,
                      onPressed: loading ? null : _toggleDictation,
                    ),
                  ],
                  const SizedBox(width: PaiSpacing.sm),
                  if (_stopTurn != null)
                    HudIconButton(
                      key: const Key('chat-stop'),
                      tooltip: 'Stop',
                      icon: Icons.stop_rounded,
                      filled: true,
                      active: true,
                      onPressed: _stop,
                    )
                  else
                    HudIconButton(
                      tooltip: 'Send',
                      icon: Icons.arrow_upward_rounded,
                      filled: true,
                      active: true,
                      onPressed: loading || (_attachments?.uploading ?? false) ? null : _submit,
                    ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}

/// The quiet look's input surface: raised, rounded, hairline border that turns accent while the field has focus.
/// With [enabled] false (HUD look) the child is returned as is.
class _QuietInputSurface extends StatelessWidget {
  const _QuietInputSurface({required this.enabled, required this.child});
  final bool enabled;
  final Widget child;

  @override
  Widget build(BuildContext context) {
    if (!enabled) return child;
    final design = context.design;
    return Focus(
      canRequestFocus: false,
      skipTraversal: true,
      child: Builder(
        builder: (context) {
          final focused = Focus.of(context).hasFocus;
          return AnimatedContainer(
            duration: PaiMotion.durationOf(context, PaiMotion.quick),
            curve: PaiMotion.standard,
            padding: const EdgeInsets.symmetric(horizontal: PaiSpacing.xs),
            decoration: BoxDecoration(
              color: design.raised,
              borderRadius: BorderRadius.circular(design.sheetRadius),
              border: Border.all(
                color: focused ? design.accent.withValues(alpha: 0.65) : design.hairlineStrong,
                width: focused ? 1.5 : 1,
              ),
              boxShadow: design.cardShadow,
            ),
            child: child,
          );
        },
      ),
    );
  }
}

/// The files waiting to be sent with the next message: name, upload progress or failure, and a remove button.
class AttachmentChips extends StatelessWidget {
  const AttachmentChips({super.key, required this.items, required this.onRemove});
  final List<ChatAttachment> items;
  final ValueChanged<ChatAttachment> onRemove;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return Padding(
      padding: const EdgeInsets.only(bottom: PaiSpacing.sm),
      child: Align(
        alignment: Alignment.centerLeft,
        child: Wrap(
          spacing: 6,
          runSpacing: 4,
          children: [
            for (final a in items)
              InputChip(
                key: Key('attachment-${a.localId}'),
                avatar: a.uploading
                    ? const SizedBox(width: 14, height: 14, child: CircularProgressIndicator(strokeWidth: 2))
                    : Icon(
                        a.failed ? Icons.error_outline : Icons.description_outlined,
                        size: 16,
                        color: a.failed ? scheme.error : null,
                      ),
                label: Text(a.failed ? '${a.name}: ${a.error}' : a.name, overflow: TextOverflow.ellipsis),
                labelStyle: a.failed ? TextStyle(color: scheme.error) : null,
                onDeleted: () => onRemove(a),
                deleteButtonTooltipMessage: 'Remove',
              ),
          ],
        ),
      ),
    );
  }
}

/// The "/" menu above the input: each command with its usage and what it does. Tapping one fills the input.
class SlashCommandMenu extends StatelessWidget {
  const SlashCommandMenu({super.key, required this.commands, required this.selected, required this.onPick});
  final List<SlashCommand> commands;
  final int selected;
  final ValueChanged<SlashCommand> onPick;

  @override
  Widget build(BuildContext context) {
    if (commands.isEmpty) return const SizedBox.shrink();
    final scheme = Theme.of(context).colorScheme;
    final muted = TextStyle(color: context.pai.muted);
    return Container(
      constraints: const BoxConstraints(maxHeight: 220),
      margin: const EdgeInsets.only(bottom: PaiSpacing.sm),
      // A Material (not a coloured box) so the rows' highlight and ink show.
      child: Material(
        color: scheme.surface,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(10),
          side: BorderSide(color: PaiColors.border),
        ),
        clipBehavior: Clip.antiAlias,
        child: ListView(
          shrinkWrap: true,
          padding: const EdgeInsets.symmetric(vertical: 4),
          children: [
            for (var i = 0; i < commands.length; i++)
              ListTile(
                key: Key('slash-${commands[i].name}'),
                dense: true,
                selected: i == selected,
                title: Text(commands[i].usage, style: const TextStyle(fontFamily: 'monospace')),
                subtitle: Text(commands[i].summary, style: muted),
                onTap: () => onPick(commands[i]),
              ),
          ],
        ),
      ),
    );
  }
}

// =====================================================================
// Message bubble
// =====================================================================

/// One chat message. Public so widget tests can render it without the whole screen.
@visibleForTesting
class ChatMessageBubble extends StatelessWidget {
  final ChatMessage message;
  final bool streaming;
  const ChatMessageBubble({super.key, required this.message, required this.streaming});

  static String _time(DateTime t) {
    final l = t.toLocal();
    return '${l.hour.toString().padLeft(2, '0')}:${l.minute.toString().padLeft(2, '0')}';
  }

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final text = Theme.of(context).textTheme;
    final isUser = message.role == 'user';
    final accent = isUser ? PaiColors.teal : scheme.primary;
    final maxW = (MediaQuery.sizeOf(context).width * 0.82).clamp(0.0, 640.0);
    final design = context.design;
    final quiet = !design.brackets;
    // Quiet: the user's message is a tinted bubble, PAI's sits on the raised surface; no coloured borders or glow.
    final BoxDecoration bubbleDecoration = quiet
        ? BoxDecoration(
            borderRadius: BorderRadius.only(
              topLeft: const Radius.circular(18),
              topRight: const Radius.circular(18),
              bottomLeft: Radius.circular(isUser ? 18 : 6),
              bottomRight: Radius.circular(isUser ? 6 : 18),
            ),
            color: isUser ? scheme.primaryContainer : design.raised,
            border: isUser ? null : Border.all(color: design.hairline),
          )
        : BoxDecoration(
            borderRadius: BorderRadius.only(
              topLeft: const Radius.circular(PaiRadii.md),
              topRight: const Radius.circular(PaiRadii.md),
              bottomLeft: Radius.circular(isUser ? PaiRadii.md : 2),
              bottomRight: Radius.circular(isUser ? 2 : PaiRadii.md),
            ),
            color: isUser
                ? scheme.secondaryContainer.withValues(alpha: 0.55)
                // Theme-aware: markdown text/code colours come from the palette and must
                // sit on a matching surface (a fixed dark bubble made light mode unreadable).
                : (context.pai.dark ? PaiColors.bg2.withValues(alpha: 0.85) : PaiColors.lightSurface),
            border: Border.all(color: accent.withValues(alpha: isUser ? 0.35 : 0.28)),
            boxShadow: streaming
                ? [BoxShadow(color: accent.withValues(alpha: 0.18), blurRadius: 16, spreadRadius: -4)]
                : null,
          );

    return Align(
      alignment: isUser ? Alignment.centerRight : Alignment.centerLeft,
      child: Padding(
        padding: const EdgeInsets.symmetric(vertical: PaiSpacing.sm),
        child: ConstrainedBox(
          constraints: BoxConstraints(maxWidth: maxW),
          child: Semantics(
            container: true,
            label: '${isUser ? 'You' : 'Assistant'} said',
            child: Column(
              crossAxisAlignment: isUser ? CrossAxisAlignment.end : CrossAxisAlignment.start,
              children: [
                Padding(
                  padding: const EdgeInsets.only(bottom: 4, left: 2, right: 2),
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Text(
                        quiet ? (isUser ? 'You' : 'PAI') : (isUser ? 'YOU' : 'PAI'),
                        style: quiet
                            ? text.labelMedium?.copyWith(color: context.pai.muted, fontWeight: FontWeight.w600)
                            : text.labelSmall?.copyWith(color: accent, letterSpacing: 2.5),
                      ),
                      const SizedBox(width: 8),
                      Text(_time(message.createdAt), style: context.pai.mono(size: 11, faint: true)),
                    ],
                  ),
                ),
                DecoratedBox(
                  decoration: bubbleDecoration,
                  child: Padding(
                    padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 11),
                    child: isUser
                        // What the user typed is shown verbatim (never interpreted as markdown).
                        ? Column(
                            crossAxisAlignment: CrossAxisAlignment.end,
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              SelectableText(message.content, style: text.bodyLarge),
                              if (message.attachments.isNotEmpty)
                                Padding(
                                  padding: const EdgeInsets.only(top: 6),
                                  child: Wrap(
                                    spacing: 6,
                                    runSpacing: 4,
                                    alignment: WrapAlignment.end,
                                    children: [
                                      for (final n in message.attachments)
                                        Chip(
                                          key: Key('sent-attachment-$n'),
                                          avatar: const Icon(Icons.description_outlined, size: 16),
                                          label: Text(n, overflow: TextOverflow.ellipsis),
                                          visualDensity: VisualDensity.compact,
                                        ),
                                    ],
                                  ),
                                ),
                            ],
                          )
                        : Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              MarkdownMessage(data: message.content, streaming: streaming),
                              if (streaming) const Padding(padding: EdgeInsets.only(top: 4), child: BlinkingCursor()),
                            ],
                          ),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

// =====================================================================
// Status line ("assistant is working")
// =====================================================================

class _StatusLine extends StatelessWidget {
  final String message;
  final bool failure;
  final bool finished;
  final VoidCallback? onTap;
  const _StatusLine({required this.message, this.failure = false, this.finished = false, this.onTap});

  /// The collapsed summary of a finished request ("Done · 3 steps"); tap to read the steps.
  factory _StatusLine.progress(RequestProgress p, {VoidCallback? onTap}) =>
      _StatusLine(message: p.title, failure: p.failed, finished: true, onTap: onTap);

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final color = failure ? scheme.error : (finished ? scheme.onSurfaceVariant : scheme.primary);
    final Widget lead = failure
        ? Icon(Icons.error_outline, size: 16, color: color)
        : finished
        ? Icon(Icons.check_circle_outline, size: 16, color: color)
        : ThinkingDots(color: color);
    final row = Row(
      mainAxisSize: MainAxisSize.min,
      children: [
        lead,
        const SizedBox(width: 10),
        Flexible(
          child: Text(
            message.toUpperCase(),
            maxLines: 2,
            overflow: TextOverflow.ellipsis,
            style: Theme.of(context).textTheme.labelSmall?.copyWith(color: color, letterSpacing: 1.8),
          ),
        ),
        if (onTap != null) Icon(Icons.chevron_right, size: 16, color: color),
      ],
    );
    return Padding(
      padding: const EdgeInsets.fromLTRB(2, PaiSpacing.xs, 2, PaiSpacing.md),
      child: onTap == null
          ? row
          : Semantics(
              button: true,
              label: 'Show steps',
              child: InkWell(onTap: onTap, borderRadius: BorderRadius.circular(6), child: row),
            ),
    );
  }
}

/// Bottom sheet listing a request's stages and tool steps in order, live while it runs.
class _ProgressSheet extends StatelessWidget {
  final RequestProgress progress;
  const _ProgressSheet({required this.progress});

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return SafeArea(
      child: ConstrainedBox(
        constraints: BoxConstraints(maxHeight: MediaQuery.of(context).size.height * 0.6),
        child: ListenableBuilder(
          listenable: progress,
          builder: (_, _) => ListView(
            shrinkWrap: true,
            padding: const EdgeInsets.fromLTRB(PaiSpacing.lg, 0, PaiSpacing.lg, PaiSpacing.lg),
            children: [
              Text(progress.title, style: Theme.of(context).textTheme.titleSmall),
              const SizedBox(height: PaiSpacing.sm),
              if (progress.isEmpty) Text('Nothing yet…', style: TextStyle(color: scheme.onSurfaceVariant)),
              for (final e in progress.entries) _ProgressRows.row(context, e),
            ],
          ),
        ),
      ),
    );
  }
}

/// A request's lines like a coding agent's activity: each stage and step with its mark and time, and under a finished
/// step what it produced ("⎿ 12 entries"). [inline] in the chat (steps only, once there are any: the status line above
/// already says the stage) or the full list in the Details sheet.
class _ProgressRows extends StatelessWidget {
  final RequestProgress progress;
  final bool inline;
  const _ProgressRows({required this.progress, this.inline = false});

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: progress,
      builder: (context, _) {
        final lines = [
          for (final e in progress.entries)
            if (!inline || e.taskId != null) e,
        ];
        if (lines.isEmpty) return const SizedBox.shrink();
        return Padding(
          padding: const EdgeInsets.fromLTRB(4, 0, 2, PaiSpacing.md),
          child: Column(
            key: const Key('chat-activity'),
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [for (final e in lines) row(context, e)],
          ),
        );
      },
    );
  }

  static Widget row(BuildContext context, ProgressEntry e) {
    final scheme = Theme.of(context).colorScheme;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SizedBox(
            width: 20,
            child: switch (e.state) {
              ProgressState.running => const SizedBox(
                width: 12,
                height: 12,
                child: CircularProgressIndicator(strokeWidth: 2),
              ),
              ProgressState.pending => Icon(Icons.circle_outlined, size: 14, color: scheme.outline),
              ProgressState.waiting => Icon(Icons.pan_tool_outlined, size: 14, color: scheme.tertiary),
              ProgressState.ok => Icon(Icons.check, size: 16, color: scheme.primary),
              ProgressState.failed => Icon(Icons.close, size: 16, color: scheme.error),
            },
          ),
          const SizedBox(width: 8),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  e.deviceName != null && e.taskId != null ? '${e.text} · ${e.deviceName}' : e.text,
                  style: TextStyle(
                    color: e.state == ProgressState.failed
                        ? scheme.error
                        : e.state == ProgressState.pending
                        ? scheme.onSurfaceVariant
                        : null,
                  ),
                ),
                if (e.state == ProgressState.ok && e.summary != null)
                  Text(
                    '⎿ ${e.summary}',
                    key: Key('chat-step-result-${e.taskId}'),
                    style: TextStyle(color: scheme.onSurfaceVariant, fontSize: 12),
                  ),
              ],
            ),
          ),
          if (e.duration != null) ...[
            const SizedBox(width: 8),
            Text(
              progressDurationLabel(e.duration!),
              style: TextStyle(color: scheme.onSurfaceVariant, fontFeatures: const [FontFeature.tabularFigures()]),
            ),
          ],
        ],
      ),
    );
  }
}
