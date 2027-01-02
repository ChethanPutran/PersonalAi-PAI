import 'dart:async';
import 'dart:io';

import 'agents/agent_recovery.dart';
import 'agents/agent_service.dart';
import 'transfer/transfer_api.dart';
import 'transfer/transfer_handler.dart';
import 'transfer/transfer_policy.dart';
import 'transfer/transfer_tracker.dart';
import 'cloud_server/cloud_server.dart';
import 'channels/channel_api.dart';
import 'channels/log_streaming.dart';
import 'device/known_folders_reporter.dart';
import 'device/linux_known_folders.dart';
import 'device/linux_resource_probe.dart';
import 'device/resource_reporter.dart';
import 'device/resource_sharing.dart';
import 'terminal/terminal_api.dart';
import 'ui/devices/add_device_page.dart';
import 'ui/help/help_screen.dart';
import 'ui/terminal/open_terminal.dart';
import 'ui/terminal/terminal_quiet.dart';
import 'ui/shell/boot_screen_quiet.dart';
import 'ui/shell/offline_banner.dart';
import 'ui/channels/start_log_sheet.dart';
import 'device/device_switches.dart';
import 'ui/notes/notes_screen.dart';
import 'ui/skills/skills_screen.dart';
import 'todo/todo_api.dart';
import 'ui/todo/todo_screen.dart';
import 'integrations/integrations_api.dart';
import 'ui/watches/watches_screen.dart';
import 'notes/notes_api.dart';
import 'skills/skills_api.dart';
import 'watch/watch_api.dart';
import 'ui/transfers/transfers_screen.dart';
import 'ui/documents/documents_screen.dart';
import 'documents/uploads_api.dart';
import 'overlay/overlay_controller.dart';
import 'ui/agents/agents_screen.dart';
import 'ui/voice/voice_approval_prompts.dart';
import 'ui/voice/voice_screen.dart';
import 'ui/voice/voice_call_bubble.dart';
import 'services/voice/voice_call.dart';
import 'services/voice/wake_word.dart';
import 'services/voice/wake/openwakeword_detector.dart';
import 'services/voice/wake/wake_models.dart';
import 'services/voice/wake/wake_word_controller.dart';
import 'services/voice/wake/wake_background.dart';
import 'services/voice/wake/background_voice.dart';
import 'services/voice/voice_controller.dart';
import 'services/voice/voice_tuning.dart';

import 'package:path_provider/path_provider.dart';

import 'plugins/permissions/permission_labels.dart';
import 'plugins/reconcile_gate.dart';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/scheduler.dart';
import 'package:pai_mobile/device/repositories/device_repository.dart';
import 'package:pai_mobile/notifications/notification_service.dart';
import 'package:pai_mobile/notifications/push_service.dart';
import 'package:pai_mobile/protocol/device_enums.dart';
import 'package:pai_mobile/schedules/schedule_service.dart';
import 'package:pai_mobile/models/schedule.dart';
import 'package:pai_mobile/ui/schedules/schedule_editor_sheet.dart';
import 'package:pai_mobile/ui/schedules/schedules_screen.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'appearance/app_look.dart';
import 'auth/auth_service.dart';
import 'config/app_config.dart';
import 'core/api/api_client.dart';

import 'models/device.dart';
import 'device/device_registration.dart';
import 'device/device_connection_service.dart';

import 'chat/chat_service.dart';
import 'chat/chat_handoff.dart';
import 'home/home_overview.dart';
import 'home/plugin_availability.dart';
import 'home/saved_prompts_controller.dart';

import 'plugins/permission_reporter.dart';
import 'plugins/plugin_manager.dart';
import 'plugins/plugin_service.dart';
import 'plugins/builtin_plugins.dart';
import 'profile/account_service.dart';
import 'plugins/plugin_installer.dart';
import 'plugins/plugin_repository.dart';
import 'plugins/plugin_registry.dart';
import 'plugins/plugin_settings.dart';
import 'plugins/plugin_command_handler.dart';
import 'plugins/plugin_command_router.dart';
import 'plugins/remote_lifecycle.dart';
import 'ui/profile/server_section.dart';
import 'device/remote_access.dart';
import 'plugins/runtime/desktop_files_guard.dart';
import 'plugins/runtime/plugin_runtime.dart';

import 'plugins/capability_dispatcher.dart';

import 'tasks/task_event_stream.dart';
import 'tasks/task_service.dart';

import 'ui/auth/login_screen.dart';
import 'ui/auth/welcome_screen.dart';
import 'ui/chat/chat_screen.dart';
import 'ui/plugins/plugins_screen.dart';
import 'ui/tasks/tasks_screen.dart';
import 'profile/profile_service.dart';
import 'profile/settings_service.dart';
import 'ui/profile/profile_screen.dart';
import 'documents/document_api.dart';
import 'documents/document_indexer.dart';
import 'documents/document_index_service.dart';
import 'ui/devices/devices_screen.dart';
import 'ui/home/home_screen.dart';
import 'ui/shell/pai_shell.dart';
import 'ui/shell/pai_tab.dart';
import 'ui/shell/tab_switcher.dart';
import 'appearance/appearance_service.dart';
import 'core/pai_links.dart';
import 'notifications/notification_feed_api.dart';
import 'learned/learned_api.dart';
import 'suggestions/suggestion_api.dart';
import 'ui/notifications/pai_notifications.dart';
import 'ui/search/pai_search.dart';
import 'ui/theme/theme.dart';
import 'ui/widgets/hud/hud.dart';

import 'tasks/local_task_runner.dart'; // NEW
import 'ui/tasks/test_task_screen.dart'; // NEW

class PaiApp extends StatefulWidget {
  const PaiApp({super.key});

  @override
  State<PaiApp> createState() => _PaiAppState();
}

class _PaiAppState extends State<PaiApp> with WidgetsBindingObserver {
  // Not final: changing the server in Profile builds fresh clients for the new address (see _applyServer).
  late AuthService auth;
  late ApiClient api;
  late BuiltinPluginsController _builtinPlugins;
  late AccountService _accountService;

  /// Shown once on the sign-in screen after the server address changed (why the user was signed out).
  String? _serverNotice;

  /// Quiet look: an account was just created here and has not seen "Welcome to PAI" (shown once, then Home).
  bool _welcomePending = false;
  String? deviceId;
  final GlobalKey<NavigatorState> _navigatorKey = GlobalKey<NavigatorState>();

  DeviceInfo? _device;

  PluginManager? _pluginManager;
  CapabilityDispatcher? _dispatcher;
  LocalTaskRunner? _testTaskRunner;

  ChatService? _chatService;
  AgentRecovery? _agentRecovery;
  TransferHandler? _transfers; // sends / receives files for the backend (see lib/transfer)
  TransferTracker? _transferTracker; // live progress shown in the Transfers screen
  CloudServerController? _cloudServer; // the user's PAI-managed cloud server (Profile → Devices)
  WakeWordController? _wakeWord; // listens for the chosen wake word (also in the background on Android)
  BackgroundVoiceSession? _backgroundVoice; // a wake-word conversation running without opening the app
  // The voice call outlives its screen: a floating bubble returns to it (PAI-FE-012).
  final VoiceCall _voiceCall = VoiceCall();
  VoiceApprovalPrompts? _voiceApprovals; // asks for the call's approvals on any screen and over other apps
  WakeBackground? _wakeBackground;
  OverlayController? _overlay;
  TaskService? _taskService;
  ScheduleService? _scheduleService;
  DeviceConnectionService? _connectionService;

  /// What the owner allows other devices to do to this one (pushed by the backend; see
  /// [RemoteAccessController]) and the device-side handling of install requests.
  RemoteAccessController? _remoteAccess;
  HttpChannelApi? _channelApi; // live logs (lib/channels): started only by the user, from the Agents screen
  KnownFoldersReporter? _knownFolders; // tells the backend this device's real folder paths
  ResourceSharingController? _resourceSharing; // this device's "Share resource usage" switch
  LogStreamingController? _logStreaming; // this device's "Allow log streaming" switch
  HttpTerminalApi? _terminalApi; // live terminal (lib/terminal): opened only by the user, with their password
  RemoteLifecycle? _remoteLifecycle;

  ProfileService? _profileService;
  DeviceRepository? _deviceRepository;

  late final SettingsService _settingsService = SettingsService(
    initial: {'notifications': true, 'auto_sync': true},
    onChanged: (values) async {
      final prefs = await SharedPreferences.getInstance();
      for (final e in values.entries) {
        await prefs.setBool('settings.${e.key}', e.value);
      }
    },
  );

  /// Which look (quiet or HUD) the server wants; the last answer is kept for the next start (design PAI-FE-011).
  late final AppearanceService _appearance = AppearanceService(
    read: () async => (await SharedPreferences.getInstance()).getString(_lookKey),
    write: (wire) async => (await SharedPreferences.getInstance()).setString(_lookKey, wire),
  );
  static const String _lookKey = 'appearance.look';

  /// The per-user live task feed (SSE `GET /tasks/events`): owned here, started after sign-in,
  /// stopped on logout. The Tasks screens consume it; nothing polls.
  TaskEventStream? _taskEventStream;

  /// Broadcast stream of `task.*` / `plan.*` events received over the device WebSocket.
  /// (Still used by the Reminders screen; the Tasks screens use [_taskEventStream].)
  final _taskEventsController = StreamController<Map<String, dynamic>>.broadcast(); // NEW
  String? _initialUserId;
  bool _booting = true;
  bool _initializing = false;
  String? _initError;

  /// Requests typed on Home, waiting for the Assistant screen to send them.
  final ChatHandoff _handoff = ChatHandoff();

  /// "Open this item" from search and notifications: the screen that shows it takes the pending link.
  final PaiLinks _links = PaiLinks();

  /// What Home lists besides its input; built once the services exist and dropped on sign-out.
  HomeOverview? _homeOverview;
  SavedPromptsController? _savedPrompts;
  PaiNotifications? _notifications;

  /// Where the notifications' "read" time is kept on this device.
  static const _notificationsReadKey = 'notifications_read_at';

  int page = 0;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _voiceCall.onOpenScreen = () => unawaited(_openVoiceFromOverlay());
    _voiceCall.addListener(_onVoiceCallChanged);
    _settingsService.addListener(_onSettingsChanged);
    _appearance.addListener(_onSettingsChanged);
    unawaited(_restoreSettings());
    auth = AuthService(baseUrl: AppConfig.baseUrl);
    api = ApiClient(baseUrl: AppConfig.baseUrl, auth: auth);
    // The stored look first (no flash of the wrong one), then the server's answer.
    unawaited(_appearance.restore().then((_) => _appearance.refresh(api)));
    _builtinPlugins = BuiltinPluginsController(api: api);
    _accountService = AccountService(api: api);

    PushService.onNotificationTap = (data) {
      if (mounted) setState(() => page = PaiTab.reminders.index);
    };

    // A schedule fired while the app is open: have the task list reload once. The server finishes
    // the task a moment after sending the push, so wait briefly. (The live feed normally delivers
    // this by itself; this covers a feed that missed it.)
    PushService.onScheduleFired = (_) {
      Future<void>.delayed(const Duration(seconds: 2), () {
        if (mounted) _taskEventStream?.requestRefresh('schedule_fired');
      });
    };

    _bootstrap();
  }

  /// Where a received file goes when the sender named no folder: a phone's app folder (no storage permission needed),
  /// a desktop's ~/PAI Transfers.
  Future<String> _transferInbox() async {
    if (Platform.isAndroid) {
      try {
        final d = await getExternalStorageDirectory();
        if (d != null) return '${d.path}/PAI Transfers';
      } catch (_) {}
      return '${(await getApplicationDocumentsDirectory()).path}/PAI Transfers';
    }
    final home = Platform.environment['HOME'];
    return home != null && home.isNotEmpty
        ? '$home/PAI Transfers'
        : '${(await getApplicationDocumentsDirectory()).path}/PAI Transfers';
  }

  void _openDocuments() {
    final context = _navigatorKey.currentContext;
    if (context == null || !context.mounted) return;
    Navigator.of(context)
        .push(MaterialPageRoute<void>(builder: (_) => DocumentsScreen(api: HttpDocumentUploadsApi(api))));
  }

  /// "Live log": the user picks a device and a file; nothing else starts a channel.
  void _openLiveLog({String? onDevice}) {
    final channelApi = _channelApi;
    final context = _navigatorKey.currentContext;
    if (channelApi == null || context == null || !context.mounted) return;
    openLiveLog(
      context,
      api: channelApi,
      devices: () => _deviceRepository?.devices ?? const [],
      thisDeviceId: deviceId,
      initialDeviceId: onDevice,
    );
  }

  /// "Terminal": the user picks a connected device and types their password; nothing else opens a shell.
  void _openTerminal({String? onDevice}) {
    final terminalApi = _terminalApi;
    final context = _navigatorKey.currentContext;
    if (terminalApi == null || context == null || !context.mounted) return;
    openTerminal(
      context,
      api: terminalApi,
      // From a device's page: only that device to pick.
      devices: () => [
        for (final d in _deviceRepository?.devices ?? const <DeviceInfo>[])
          if (onDevice == null || d.id == onDevice) d,
      ],
      thisDeviceId: deviceId,
    );
  }

  /// The jobs PAI is watching, each with a Show log (live while it runs, the end of the file once it is over).
  void _openWatches() {
    final channelApi = _channelApi;
    final context = _navigatorKey.currentContext;
    if (channelApi == null || context == null || !context.mounted) return;
    Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => WatchesScreen(
          api: HttpWatchApi(api),
          channels: channelApi,
          devices: () => _deviceRepository?.devices ?? const [],
        ),
      ),
    );
  }

  void _openTransfers() {
    final tracker = _transferTracker;
    final context = _navigatorKey.currentContext;
    if (tracker == null || context == null || !context.mounted) return;
    Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => TransfersScreen(
          tracker: tracker,
          devices: () => _deviceRepository?.devices ?? const [],
          thisDeviceId: deviceId,
          policy: _transfers?.policy,
        ),
      ),
    );
  }

  /// "Talk" on the floating button: the microphone needs the app in the foreground (the native side already
  /// brought it forward), so open the same voice screen as in chat.
  Future<void> _openVoiceFromOverlay() async {
    final context = _navigatorKey.currentContext;
    final chat = _chatService;
    final id = deviceId;
    if (context == null || !context.mounted || chat == null || id == null) return;
    if (_openingVoice) return; // the bubble, the notification and the panel can all ask at once
    _openingVoice = true;
    try {
      await VoiceScreen.open(context, chat: chat, deviceId: id);
    } finally {
      _openingVoice = false;
    }
  }

  bool _openingVoice = false;

  /// The wake word: the detector listens on this device's microphone only while the app is in front and the user has switched
  /// it on and picked a word (Profile -> Preferences). Hearing it opens the voice screen, like the Talk button.
  WakeWordController _buildWakeWord() {
    final service = WakeWordService(api);
    return WakeWordController(
      detector: OpenWakeWordDetector(WakeModelStore(api)),
      resolveWord: (id) async {
        final catalog = await service.load();
        if (!catalog.enabled) return null;
        for (final w in catalog.words) {
          if (w.id == id) return w;
        }
        return null;
      },
      background: _wakeBackground ??= AndroidWakeBackground.platformAvailable
          ? AndroidWakeBackground()
          : const NoWakeBackground(),
      // In front: the voice screen. In the background: NO screen, a hands-free turn shown in the accessibility panel.
      onWake: (inBackground) => inBackground ? _runBackgroundVoice() : _openVoiceFromOverlay(),
    );
  }

  /// The wake word was heard while the app is in the background: talk without opening the app. The floating accessibility
  /// panel (and the service notification, when the panel is off) shows listening / thinking / speaking and an End button.
  Future<void> _runBackgroundVoice() async {
    final chat = _chatService;
    final id = deviceId;
    if (chat == null || id == null || _backgroundVoice != null) return;
    final tuning = await VoiceTuningStore.load();
    final overlay = _overlay;
    final session = BackgroundVoiceSession(
      controller: VoiceController.create(api: api, chat: chat, deviceId: id, tuning: tuning),
      hud: _PanelHud(overlay, _wakeBackground),
    );
    _backgroundVoice = session;
    overlay?.onVoiceEnd = () => unawaited(session.end());
    try {
      await session.run();
    } finally {
      overlay?.onVoiceEnd = null;
      _backgroundVoice = null;
    }
  }

  bool _appAway = false;
  bool _voicePanelShown = false;

  /// Keeps the wake word off during a call and, with the app in the background, shows the call in the accessibility
  /// panel when the bubble over other apps is not allowed (the notification shows it either way).
  void _onVoiceCallChanged() {
    final c = _voiceCall.controller;
    _wakeWord?.setCallActive(c != null);
    final overlay = _overlay;
    if (overlay == null || _backgroundVoice != null) return; // a wake-word turn owns the panel
    if (c == null || !_appAway) {
      if (_voicePanelShown) {
        _voicePanelShown = false;
        overlay.onVoiceEnd = null;
        unawaited(overlay.clearVoice());
      }
      return;
    }
    unawaited(() async {
      if (await _voiceCall.background.canDrawOverlays()) return; // the bubble over other apps shows it
      _voicePanelShown = true;
      overlay.onVoiceEnd = () => unawaited(_voiceCall.end());
      final phase = VoiceCall.phaseOf(c);
      await overlay.showVoice(phase == 'muted' ? 'listening' : phase, c.userCaption);
    }());
  }

  /// Back in the foreground: an agent may have been paused or finished while the app was away.
  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    _appAway = state == AppLifecycleState.paused || state == AppLifecycleState.hidden;
    if (state == AppLifecycleState.resumed || _appAway) _onVoiceCallChanged();
    _wakeWord?.setForeground(state == AppLifecycleState.resumed); // no microphone in the background
    _overlay?.appLifecycleChanged(); // the floating panel asks only while the app is NOT in front
    if (state == AppLifecycleState.resumed) {
      unawaited(_agentRecovery?.check() ?? Future<void>.value());
      unawaited(_knownFolders?.report() ?? Future<bool>.value(false));
      unawaited(_appearance.refresh(api)); // the admin may have switched the look meanwhile
    }
  }

  Future<bool> _requestPluginPermissionConsent({
    required String pluginName,
    required String nativeModule,
    required List<String> permissions,
  }) async {
    final context = _navigatorKey.currentContext;

    if (context == null || !mounted) {
      debugPrint(
        '[PaiApp] consent skipped for $pluginName: '
        'context=${context != null} mounted=$mounted',
      );
      return false;
    }
    debugPrint(
      '[PaiApp] consent dialog for $pluginName '
      '($nativeModule): $permissions',
    );

    // A remote install is waiting for this answer: tell whoever asked.
    unawaited(_remoteLifecycle?.awaitingPermission() ?? Future<void>.value());

    final approved = await showDialog<bool>(
      context: context,
      barrierDismissible: false,
      builder: (dialogContext) => AlertDialog(
        title: Text('$pluginName requires permission'),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text('This plugin is requesting access to:'),
            const SizedBox(height: 12),
            ...permissions.map((permission) {
              final label = describePermission(permission);
              final warn = Theme.of(dialogContext).colorScheme.error;
              return Padding(
                padding: const EdgeInsets.symmetric(vertical: 6),
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Icon(
                      label.sensitive ? Icons.warning_amber_rounded : Icons.security,
                      size: 18,
                      color: label.sensitive ? warn : null,
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(label.title, style: const TextStyle(fontWeight: FontWeight.w600)),
                          if (label.detail.isNotEmpty)
                            Text(label.detail, style: Theme.of(dialogContext).textTheme.bodySmall),
                        ],
                      ),
                    ),
                  ],
                ),
              );
            }),
          ],
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(dialogContext, false), child: const Text('Deny')),
          FilledButton(onPressed: () => Navigator.pop(dialogContext, true), child: const Text('Allow')),
        ],
      ),
    );

    debugPrint('[PaiApp] consent result for $pluginName: $approved');
    unawaited(_remoteLifecycle?.permissionAnswered() ?? Future<void>.value());
    return approved == true;
  }

  // ----------------------------------------------------------------
  // Boot
  // ----------------------------------------------------------------

  Future<void> _bootstrap() async {
    await auth.restore();

    if (!mounted) return;
    setState(() => _booting = false);

    await NotificationService.init();

    if (auth.isAuthenticated) {
      unawaited(_initialize());
    }
  }

  // ----------------------------------------------------------------
  // Initialize (after login or from restored token)
  // ----------------------------------------------------------------

  Future<void> _initialize() async {
    if (_initializing) return;
    setState(() {
      _initializing = true;
      _initError = null;
    });

    try {
      // --------------------------------------------------------
      // 1. Register device (backend assigns device id, attached
      //    to the authenticated user).
      // --------------------------------------------------------
      // Everything this install keeps per device (its id, installed plugins, plugin settings) is kept per ACCOUNT:
      // another account signing in on the same app never sees, loads or reports this account's plugins.
      final accountId = auth.userId;
      if (accountId == null || accountId.isEmpty) throw StateError('No signed-in account');
      final registration = DeviceRegistration(api, accountId: accountId);
      final device = await registration.register();
      final id = device.id;
      debugPrint('[PaiApp] Device registered: $id');

      // From now on every call names this device (the backend tells local from remote with it).
      api.deviceId = id;

      // The owner's switches for THIS device. Nothing remote is allowed until the backend says so.
      _remoteAccess?.dispose();
      final remoteAccess = RemoteAccessController(api: api, deviceId: id);
      _logStreaming?.dispose();
      final channelApi = HttpChannelApi(api);
      final terminalApi = HttpTerminalApi(api);
      final logStreaming = LogStreamingController(api: channelApi, deviceId: id);
      unawaited(logStreaming.refresh());
      _resourceSharing?.dispose();
      final resourceReporter = ResourceReporter(linux: !kIsWeb && Platform.isLinux ? LinuxResourceProbe() : null);
      final resourceSharing = ResourceSharingController(
        api: ResourceSharingApi(api),
        deviceId: id,
        reporter: resourceReporter,
      );
      unawaited(resourceSharing.refresh());
      // Where this device keeps its home, Downloads, ...: the backend resolves folder names and `~` with it.
      _knownFolders = KnownFoldersReporter(
        api: api,
        deviceId: id,
        store: PrefsKnownFoldersStore(id),
        readFolders: !kIsWeb && Platform.isLinux ? readLinuxKnownFolders : null,
      );
      unawaited(_knownFolders!.report());

      // WebSocket.
      final connection = DeviceConnectionService(
        baseUrl: api.baseUrl,
        deviceId: id,
        token: auth.token,
        streamAuth: api.streamAuthQuery,
        remoteAccess: remoteAccess,
        resources: resourceReporter,
      );

      // Restore chat session (if any) so that the user can see their
      // previous messages and continue the conversation.
      final chatService = ChatService(api);
      await chatService.restoreSession();

      // --------------------------------------------------------
      // 2. Plugin runtime + service.
      // --------------------------------------------------------
      final repository = PluginRepository(api: api);
      final installer = PluginInstaller(repository, accountId: accountId);
      final configStore = PluginConfigStore(accountId: accountId);
      final runtime = PluginRuntime(
        accountId: accountId,
        invokeGuards: {
          if (!kIsWeb && Platform.isLinux)
            DesktopFilesGuard.nativeModule: DesktopFilesGuard(
              config: () => configStore.get('files'),
              home: Platform.environment['HOME'],
            ).check,
        },
      );
      if (registration.adoptedSharedDevice) {
        // Upgrade from the single shared folder: the backend confirmed this account owns the device those plugins
        // were installed for, so they are this account's. Any other account starts with none.
        await installer.adoptSharedPlugins();
        await configStore.adoptShared();
      }
      final registry = PluginRegistry();

      final pluginService = PluginService(
        installer: installer,
        repository: repository,
        runtime: runtime,
        registry: registry,
        configStore: configStore,
      );

      await pluginService.restoreInstalled();
      await _startDocumentIndexing(pluginService, runtime);

      final scheduleService = ScheduleService(api: api);
      final taskService = TaskService(api);

      // The live task feed. A 401 here means the session is dead → same flow as any other
      // unauthorized API call. The previous stream (re-login) is stopped first.
      _taskEventStream?.dispose();
      final taskEvents = TaskEventStream(
        url: api.urlFor('/tasks/events'),
        headers: () => api.authHeaders,
        onUnauthorized: auth.handleUnauthorized,
      )..start();
      final profileService = ProfileService(api: api);
      final deviceRepo = DeviceRepository(profileService: profileService);

      // Device side of install requests: enforce the switch, report stages + the final result.
      final remoteLifecycle = RemoteLifecycle(
        thisDeviceId: () => deviceId,
        access: () => remoteAccess.value,
        send: (frame) => connection.send(frame),
        reportInstall: ({required pluginId, required version, operationId, required success, error}) =>
            _pluginManager?.reportCommandInstall(
              pluginId: pluginId,
              version: version,
              operationId: operationId,
              success: success,
              error: error,
            ) ??
            Future<void>.value(),
        reportUninstall: ({required pluginId, operationId, required success, error}) =>
            _pluginManager?.reportCommandUninstall(
              pluginId: pluginId,
              operationId: operationId,
              success: success,
              error: error,
            ) ??
            Future<void>.value(),
        bindStages: (listener) => installer.onStage = listener,
      );

      // 4. Command router + handler.
      final commandRouter = PluginCommandRouter(
        service: pluginService,
        onPermissionConsent: _requestPluginPermissionConsent,
      );
      // pluginService.attachRouter(commandRouter);
      final commandHandler = PluginCommandHandler(router: commandRouter);

      // 5. Capability dispatcher — drives PluginRuntime when the
      //    backend sends an `invoke` frame from DeviceExecutor.
      final dispatcher = CapabilityDispatcher(
        registry: registry,
        installer: installer,
        runtime: runtime,
        abi: device.architecture,
      );

      // --------------------------------------------------------
      // 3. UI-facing manager.
      // --------------------------------------------------------
      final pluginManager = PluginManager(
        service: pluginService,
        api: api,
        deviceId: id,
        dispatcher: dispatcher,
        onPermissionConsent: _requestPluginPermissionConsent,
        permissionReporter: PermissionReporter(api: api, deviceId: id, status: runtime.permissionStatus),
      );

      // Load the catalog so that the PluginManager has the latest plugin
      // information before the user sees the PluginsScreen. This ensures
      // that the user sees the most up-to-date plugin information when they
      await pluginManager.loadCatalog();

      final testRunner = LocalTaskRunner(dispatcher: dispatcher);

      // Add the message handler to the connection service so that when a message is received,
      // it will be dispatched to [_handleDeviceMessage].
      connection.setMessageHandler((message) async {
        await _handleDeviceMessage(message, commandHandler);
      });

      connection.setControlHandler(({required op, required requestId}) async {
        return await _handleDeviceControl(op: op, requestId: requestId);
      });

      // Add the invoke handler to the connection service so that when an 'invoke' message is received,
      // it will be dispatched to the CapabilityDispatcher.
      connection.setInvokeHandler(({required capability, required parameters}) async {
        final result = await _runBuiltinOrDispatch(capability, parameters);
        // Coerce to Map — matches what the protocol needs.
        if (result is Map<String, dynamic>) return result;
        if (result is Map) return result.cast<String, dynamic>();
        return {'result': result};
      });

      if (!mounted) {
        connection.dispose();
        unawaited(taskEvents.dispose());
        return;
      }

      setState(() {
        _taskEventStream = taskEvents;
        deviceId = id;
        _device = device;
        _pluginManager = pluginManager;
        _connectionService = connection;
        _remoteAccess = remoteAccess;
        _channelApi = channelApi;
        _terminalApi = terminalApi;
        _logStreaming = logStreaming;
        _resourceSharing = resourceSharing;
        _remoteLifecycle = remoteLifecycle;
        _dispatcher = dispatcher;
        _chatService = chatService;
        _taskService = taskService;
        _scheduleService = scheduleService;
        _profileService = profileService;
        _deviceRepository = deviceRepo;
        _testTaskRunner = testRunner;
        _initializing = false;
      });

      await connection.connect();
      // Files moving between the user's devices: the backend tells THIS device to send or receive one; it applies
      // its own folder rules (Files plugin settings) and reports progress; the tracker feeds the Transfers screen.
      // setState: the Transfers tab shows the tracker as soon as it exists.
      if (mounted) setState(() => _transferTracker = TransferTracker(api: api)..refresh());
      _cloudServer?.dispose();
      _cloudServer = CloudServerController(api: api)..refresh();
      unawaited(_wakeWord?.dispose() ?? Future<void>.value());
      _wakeWord = _buildWakeWord()..refresh();
      _transfers = TransferHandler(
        api: HttpTransferApi(api),
        policy: TransferPolicy(
          config: () async =>
              await pluginService.configStore.get(kFilesAndroidPluginId) ??
              await pluginService.configStore.get('files'),
          filesInstalled: () =>
              pluginService.registry.byId(kFilesAndroidPluginId) != null ||
              pluginService.registry.byId('files') != null,
          isAndroid: Platform.isAndroid,
          home: Platform.environment['HOME'],
          appRoots: _transferRoots,
        ),
        defaultDir: _transferInbox,
        home: Platform.environment['HOME'],
        isAndroid: Platform.isAndroid,
      );
      _agentRecovery = AgentRecovery(
        service: AgentService(api: api),
        navigatorKey: _navigatorKey,
      );
      _voiceApprovals?.dispose();
      _voiceApprovals = VoiceApprovalPrompts(
        call: _voiceCall,
        tasks: taskService,
        navigator: _navigatorKey,
        thisDeviceId: () => deviceId,
      );
      if (Platform.isAndroid) {
        // the floating PAI button (Accessibility Service overlay)
        _overlay = OverlayController(
          agents: AgentService(api: api),
          tasks: taskService,
          openVoice: _openVoiceFromOverlay,
          thisDeviceId: () => deviceId,
          askedElsewhere: () => _voiceApprovals?.popUpTaskId,
        )..start();
      }
      unawaited(_agentRecovery!.check()); // an agent left running / paused while the app was closed

      // Ensure the initial device card reflects ONLINE the moment WS is up.
      unawaited(_refreshDevicesAfterConnect());

      // Register for push (best-effort).
      unawaited(PushService.init(api: api));
      unawaited(PushService.registerDevice(id));

      debugPrint('[PaiApp] Initialization complete');
    } on UnauthorizedException {
      debugPrint('[PaiApp] Token rejected — logging out');
      await _logout();
    } catch (e, st) {
      debugPrint('[PaiApp] Initialization failed: $e');
      debugPrintStack(stackTrace: st);

      if (!mounted) return;
      setState(() {
        _initializing = false;
        _initError = e.toString();
      });
    }
  }

  // ----------------------------------------------------------------
  // Reconcile (called on WS connect)
  // ----------------------------------------------------------------

  /// At most one reconcile in flight and one per minute: a socket that reconnects repeatedly
  /// must not repeat reconcile + catalog + update requests each time.
  final ReconcileGate _reconcileGate = ReconcileGate();

  Future<void> _reconcilePlugins() async {
    final manager = _pluginManager;
    final dispatcher = _dispatcher;

    if (manager == null || dispatcher == null) return;

    final ran = await _reconcileGate.run(() async {
      final ok = await manager.reconcileWithBackend();
      // The catalog was loaded at startup: only reload it when the reconcile changed something.
      await manager.loadCatalog(maxAge: manager.lastReconcileChangedBackend ? null : const Duration(minutes: 1));
      dispatcher.invalidateCache();
      return ok;
    });

    debugPrint(
      ran
          ? '[PaiApp] Plugin state reconciled + catalog refreshed'
          : '[PaiApp] Reconcile skipped (one ran recently or is in progress)',
    );
  }

  // ------------------------------------------------
  // Device control messages (NEW) — invoked from [_handleDeviceMessage].
  // ------------------------------------------------
  Future<bool> _handleDeviceControl({required DeviceControlOp op, required String requestId}) async {
    switch (op) {
      case DeviceControlOp.cancel:
        // `DeviceConnectionService._handleControl` already tracks the
        // cancellation internally and will discard the eventual result.
        // We have no atomic-op work to unwind here, so just acknowledge.
        return true;

      case DeviceControlOp.pause:
      case DeviceControlOp.resume:
        // No capability currently supports real pause/resume. Return
        // false so the backend knows to fall back to its wrapper-level
        // checkpoint. When a plugin (e.g. camera.record) starts
        // supporting pause, this handler forwards to it.
        return false;
    }
  }

  // ----------------------------------------------------------------
  // Device messages
  // ----------------------------------------------------------------

  Future<void> _handleDeviceMessage(Map<String, dynamic> message, PluginCommandHandler commandHandler) async {
    final type = message['type']?.toString();

    debugPrint('[PaiApp] Device message received: $type : $message');

    switch (type) {
      // ---- NEW: DeviceExecutor invoke ----
      case 'invoke':
        await _handleInvoke(message);
        return;

      // ---- NEW: task / plan events → broadcast for TasksScreen ----
      case 'task.created':
      case 'task.updated':
      case 'task.started':
      case 'task.completed':
      case 'task.failed':
      case 'task.paused':
      case 'task.resumed':
      case 'task.cancelled':
      case 'plan.created':
      case 'plan.completed':
      case 'plan.failed':
        _taskEventsController.add(message);
        return;

      case 'sync_plugins_request':
        await _handlePluginSyncRequest(message);
        return;

      case 'sync_plugins_response':
        await _handlePluginSyncResponse(message);
        return;

      // ---- Existing plugin-command protocol ----
      case 'plugin.install':
      case 'plugin.enable':
      case 'plugin.disable':
      case 'plugin.uninstall':
      case 'plugin.execute':
      case 'capability.invoke':
        await _handlePluginCommand(message, commandHandler);
        return;
      case 'plugin.config':
        await _handlePluginConfigFrame(message);
        return;
      case 'plugin.operation':
        // Live status of a remote install/uninstall (replaces polling).
        _pluginManager?.handleOperationFrame(message);
        return;
      case 'notification':
        // A new entry of the server's notification feed (the bell); nothing else happens.
        _notifications?.handleFrame(message);
        return;

      case 'transfer.upload':
      case 'transfer.download':
      case 'transfer.pause':
        // The backend asks THIS device to send / receive one file (it checked the owner's rules; the handler
        // applies this device's own). Runs in the background and reports back; never blocks the socket.
        unawaited(_transfers?.handle(message) ?? Future<void>.value());
        return;

      case 'managed_server.update':
        // Live state of the user's cloud server (creating, starting, running, stopped, removed...): no polling.
        _cloudServer?.apply(message['server']);
        return;

      case 'transfer.progress':
        _transferTracker?.apply(message['transfer']); // live speed / ETA for the Transfers screen
        return;

      case 'device.remote_access':
        // Applied by the connection service itself (it enforces it); nothing else to do.
        return;

      case 'device.presence':
        // Another of the user's devices went online/offline: update the lists live.
        final presenceId = message['device_id']?.toString();
        final repo = _deviceRepository;
        if (presenceId != null && repo != null) {
          final online = message['connected'] == true;
          if (!repo.setConnected(presenceId, online)) {
            unawaited(_refreshDevicesAfterConnect()); // a device we haven't seen yet
          }
        }
        return;

      case 'device.removed':
        final removedDeviceId = message['device_id']?.toString();

        if (removedDeviceId != null) {
          _handleDeviceRemoved(removedDeviceId);
        }
        return;
      case 'connected':
        debugPrint('[PaiApp] Backend connection confirmed');

        // Backend has just run attach_connection → DB status is now ONLINE.
        // Pull the authoritative view and republish to every consumer.
        unawaited(_refreshDevicesAfterConnect());

        // Pick up installs that were running while the socket was down.
        unawaited(_pluginManager?.loadActiveOperations() ?? Future<void>.value());

        // Plugin settings may have changed while the socket was down: take the server's word for them.
        unawaited(_pluginManager?.syncSettingsFromServer() ?? Future<void>.value());

        // Document search: tidy and (when charging) catch up. Throttled; does nothing while the setting is off.
        unawaited(DocumentIndexHub.instance?.automatic() ?? Future<IndexRunResult?>.value(null));

        unawaited(
          _reconcilePlugins().catchError((e, st) {
            debugPrint('[PaiApp] reconcile failed: $e\n$st');
          }),
        );
        return;

      case 'heartbeat_ack':
        return;

      case 'command':
      case 'event':
      case 'result':
        debugPrint('[PaiApp] $type received: $message');
        return;

      default:
        debugPrint('[PaiApp] Unknown message type: $type');
    }
  }

  // ----------------------------------------------------------------
  // DeviceExecutor invoke (NEW)
  // ----------------------------------------------------------------
  Future<void> _handleInvoke(Map<String, dynamic> message) async {
    final connection = _connectionService;
    if (connection == null) {
      debugPrint('[PaiApp] Cannot invoke: device connection unavailable');
      return;
    }

    final requestId = message['request_id']?.toString() ?? '';
    final capability = message['capability']?.toString() ?? '';

    final parameters = (message['parameters'] as Map?)?.cast<String, dynamic>() ?? {};

    try {
      final result = await _runBuiltinOrDispatch(capability, parameters);

      await connection.sendResult(requestId: requestId, success: true, result: result);
    } catch (e, st) {
      debugPrint('[PaiApp] invoke failed: $e\n$st');

      await connection.sendResult(requestId: requestId, success: false, error: e.toString());
    }
  }

  /// [setState], or after the current frame when the widget tree is being built. A screen may call back into the app
  /// while it is first built (the Capabilities tab does, and every tab is built again when the phone's More page
  /// closes). A release build has no assert to refuse that: the app stays marked dirty without ever being built again,
  /// so it no longer follows the selected tab (ISS-0499).
  void _setStateOutsideBuild(VoidCallback change) {
    if (!mounted) return;
    final scheduler = SchedulerBinding.instance;
    if (scheduler.schedulerPhase != SchedulerPhase.persistentCallbacks) {
      setState(change);
      return;
    }
    scheduler.addPostFrameCallback((_) {
      if (mounted) setState(change);
    });
  }

  Future<void> _refreshDevicesAfterConnect() async {
    final repo = _deviceRepository;
    final id = deviceId;
    final userId = auth.userId;

    if (repo == null || id == null || userId == null) {
      debugPrint(
        '[PaiApp] cannot refresh devices yet '
        '(repo=${repo != null} id=$id user=$userId)',
      );
      return;
    }

    // Optimistically flip the local copy so the UI updates instantly.
    final current = _device;
    if (current != null && current.id == id) {
      _setStateOutsideBuild(() => _device = current.copyWith(status: 'online', connected: true, isCurrent: true));
    }

    // Then fetch authoritative state from the backend.
    try {
      await repo.loadDevices(userId: userId, currentDeviceId: id);
      if (!mounted) return;
      final refreshed = repo.getDevice(id);
      if (refreshed != null) {
        setState(() => _device = refreshed);
      }
      debugPrint(
        '[PaiApp] device list refreshed after WS connect: '
        '${repo.devices.length} device(s), current=${refreshed?.status}',
      );
    } catch (e) {
      debugPrint('[PaiApp] device refresh after connect failed: $e');
    }
  }

  Future<dynamic> _runBuiltinOrDispatch(String capability, Map<String, dynamic> parameters) async {
    switch (capability) {
      case 'system.notifications.show':
        await NotificationService.show(
          title: parameters['title']?.toString() ?? 'PAI reminder',
          body: parameters['body']?.toString() ?? '',
          id: DateTime.now().millisecondsSinceEpoch & 0x7fffffff,
        );

        return {'shown': true};
    }

    final dispatcher = _dispatcher;

    if (dispatcher == null) {
      throw StateError('Plugin dispatcher is not initialized.');
    }

    return dispatcher.invoke(capability: capability, parameters: parameters);
  }

  // ----------------------------------------------------------------
  // Plugin sync (NEW)
  // ----------------------------------------------------------------
  Future<void> _handlePluginSyncRequest(Map<String, dynamic> message) async {
    final connection = _connectionService;
    final manager = _pluginManager;

    if (connection == null || manager == null) {
      debugPrint('[PaiApp] Cannot sync plugins: services not initialized');
      return;
    }

    try {
      final plugins = manager.plugins
          .where((plugin) => manager.isInstalled(plugin.id))
          .map((plugin) {
            return {
              'id': plugin.id,
              'version': plugin.version,
              'enabled': manager.isEnabled(plugin.id),
              'capabilities': plugin.capabilities,
            };
          })
          .toList(growable: false);

      await connection.send({
        'type': 'sync_plugins_response',
        'device_id': deviceId,
        'plugins': plugins,
        'timestamp': DateTime.now().toUtc().toIso8601String(),
      });

      debugPrint(
        '[PaiApp] → sync_plugins_response '
        '(${plugins.length} plugins)',
      );
    } catch (e, st) {
      debugPrint('[PaiApp] Plugin sync failed: $e');
      debugPrintStack(stackTrace: st);
    }
  }

  Future<void> _handlePluginSyncResponse(Map<String, dynamic> message) async {
    final manager = _pluginManager;
    if (manager == null) return;

    final targetDeviceId = message['device_id']?.toString();

    if (targetDeviceId == null || targetDeviceId.isEmpty) {
      debugPrint('[PaiApp] Sync response missing device_id');
      return;
    }

    // Ignore our own snapshot; local state comes from PluginService.
    if (targetDeviceId == deviceId) return;

    final plugins = message['plugins'] as List? ?? const [];

    manager.updateDevicePluginStates(targetDeviceId, plugins);

    debugPrint(
      '[PaiApp] Updated plugin states for device $targetDeviceId '
      '(${plugins.length} plugins)',
    );
  }

  // ----------------------------------------------------------------
  // Existing plugin-command bridge (unchanged)
  // ----------------------------------------------------------------

  Future<void> _handlePluginCommand(Map<String, dynamic> message, PluginCommandHandler commandHandler) async {
    final requestId = message['request_id']?.toString() ?? 'unknown';
    final type = message['type']?.toString() ?? 'unknown';

    final connection = _connectionService;
    final manager = _pluginManager;
    final dispatcher = _dispatcher;

    if (connection == null || manager == null) {
      debugPrint('[PaiApp] Cannot handle plugin command: services not initialized');
      return;
    }

    // Install/uninstall asked by the backend: the owner's switch decides (fail closed), and the
    // requester gets live stages plus a clear result.
    final lifecycle = _remoteLifecycle;
    final isLifecycle = lifecycle != null && RemoteLifecycle.handles(type);
    if (isLifecycle) {
      final refusal = await lifecycle.refuseIfNotAllowed(message);
      if (refusal != null) {
        try {
          await connection.sendResult(
            requestId: requestId,
            success: false,
            result: {'operation': type, 'plugin_id': RemoteLifecycle.pluginIdOf(message)},
            error: refusal,
          );
        } catch (e) {
          debugPrint('[PaiApp] Failed to send refusal: $e');
        }
        return;
      }
      lifecycle.begin(message);
    }

    try {
      final response = await commandHandler.handle(message);
      final success = response['success'] == true;

      // Send command result to backend.
      await connection.sendResult(
        requestId: requestId,
        success: success,
        result: response['result'],
        error: response['error']?.toString(),
      );

      if (success) {
        // Plugin installation, removal, enablement or disablement
        // may have changed capability resolution.
        dispatcher?.invalidateCache();

        manager.handleCommandResult({'success': true, 'result': response['result'], 'error': null});

        debugPrint('[PaiApp] Plugin command succeeded: $type');
        if (isLifecycle) await lifecycle.succeeded(message);
      } else {
        manager.handleCommandFailure({'success': false, 'result': response['result'], 'error': response['error']});

        debugPrint('[PaiApp] Plugin command failed: $type - ${response['error']}');
        if (isLifecycle) await lifecycle.failed(message, _commandFailureText(response['error'] ?? 'failed'));
      }
    } catch (e, st) {
      debugPrint('[PaiApp] Plugin command exception: $e');
      debugPrintStack(stackTrace: st);

      manager.handleCommandFailure({
        'success': false,
        'result': {'operation': type},
        'error': e.toString(),
      });
      if (isLifecycle) await lifecycle.failed(message, _commandFailureText(e));

      try {
        await connection.sendResult(
          requestId: requestId,
          success: false,
          result: {'operation': type},
          error: e.toString(),
        );
      } catch (sendError, sendStack) {
        debugPrint('[PaiApp] Failed to send command error: $sendError');
        debugPrintStack(stackTrace: sendStack);
      }
    } finally {
      if (isLifecycle) lifecycle.end();
    }
  }

  /// Document search (Files plugin): the phone reads the allowed folders and sends text chunks to the
  /// backend, which embeds them. Runs only while the setting is on; see [DocumentIndexService] for the rules.
  Future<void> _startDocumentIndexing(PluginService pluginService, PluginRuntime runtime) async {
    _stopDocumentIndexing();
    final dir = (await getApplicationSupportDirectory()).path;
    final service = DocumentIndexService(
      indexer: DocumentIndexer(
        api: HttpDocumentIndexApi(api),
        store: IndexStateStore(File('$dir/document_index_state.json')),
        deviceId: () => deviceId,
        allFilesAccess: runtime.allFilesAccessGranted,
        appStorageRoots: _appStorageRoots,
      ),
      api: HttpDocumentIndexApi(api),
      deviceId: () => deviceId,
      readConfig: () => pluginService.configStore.get(kFilesAndroidPluginId),
      isCharging: runtime.isCharging,
      allFilesAccess: runtime.allFilesAccessGranted,
    );
    DocumentIndexHub.instance = service;
    pluginService.onConfigApplied = (id, _) {
      if (id == kFilesAndroidPluginId) unawaited(service.settingsChanged());
    };
    service.start();
  }

  void _stopDocumentIndexing() {
    DocumentIndexHub.instance?.dispose();
    DocumentIndexHub.instance = null;
  }

  /// The folders a phone may send from / receive into by default: the app's own, plus its cache, where the
  /// system file browser puts the file the user picked in "Send a file".
  Future<List<String>> _transferRoots() async {
    final out = await _appStorageRoots();
    out.add(await _transferInbox()); // received files go here when the sender names no folder
    try {
      out.add((await getTemporaryDirectory()).path);
    } catch (_) {}
    return out;
  }

  Future<List<String>> _appStorageRoots() async {
    final out = <String>[];
    for (final f in [getApplicationDocumentsDirectory, getApplicationSupportDirectory, getExternalStorageDirectory]) {
      try {
        final d = await f();
        if (d != null) out.add(d.path);
      } catch (_) {}
    }
    return out;
  }

  /// `plugin.config`: new settings for a plugin on THIS device. Changing settings from another device is the
  /// same kind of act as installing there, so it needs the owner's "Allow remote plugin install" switch
  /// (fail closed until the backend has said what is allowed).
  Future<void> _handlePluginConfigFrame(Map<String, dynamic> message) async {
    final manager = _pluginManager;
    final access = _remoteAccess;
    if (manager == null || access == null) return;
    final target = message['device_id']?.toString();
    if (target != null && target != deviceId) return; // not for this device
    final refusal = remoteInstallRefusal(
      requestedBy: message['requested_by_device']?.toString(),
      thisDeviceId: deviceId,
      access: access.value,
    );
    if (refusal != null) {
      debugPrint('[PaiApp] refused plugin.config for ${message['plugin_id']}: $refusal');
      return;
    }
    final pluginId = message['plugin_id']?.toString();
    final config = message['config'];
    if (pluginId == null || pluginId.isEmpty || config is! Map) return;
    try {
      await manager.applyConfigFrame(pluginId, Map<String, dynamic>.from(config));
      debugPrint('[PaiApp] plugin settings applied: $pluginId');
    } catch (e) {
      debugPrint('[PaiApp] could not apply plugin settings for $pluginId: $e');
    }
  }

  /// What the backend is told when an install request failed here. A permission the user hasn't
  /// granted yet gets its own wording (the backend turns it into "allow it on the device").
  String _commandFailureText(Object error) {
    if (error is PluginPermissionPendingException || error is PluginPermissionDeniedException) {
      return 'Permission needed: $error';
    }
    return error.toString();
  }

  void _handleDeviceRemoved(String removedDeviceId) {
    _pluginManager?.removeDevicePluginStates(removedDeviceId);
  }

  // ----------------------------------------------------------------
  // Logout
  // ----------------------------------------------------------------

  Future<void> _logout() async {
    unawaited(_voiceCall.end()); // a call must not outlive the account that started it
    // The next account must not find this account's plugins running (or invokable) in the app.
    final signedOutPlugins = _pluginManager?.service;
    if (signedOutPlugins != null) {
      try {
        await signedOutPlugins.unloadAllForSignOut().timeout(const Duration(seconds: 5));
      } catch (e) {
        debugPrint('[PaiApp] unloading plugins at sign-out: $e');
      }
    }
    _stopDocumentIndexing();
    _connectionService?.dispose();
    _testTaskRunner?.dispose();
    unawaited(_taskEventStream?.dispose() ?? Future<void>.value());
    _taskEventStream = null;

    _connectionService = null;
    _agentRecovery = null;
    _voiceApprovals?.dispose();
    _voiceApprovals = null;
    _transfers = null;
    _transferTracker?.dispose();
    _transferTracker = null;
    _cloudServer?.dispose();
    _cloudServer = null;
    unawaited(_wakeWord?.dispose() ?? Future<void>.value()); // closes the microphone
    _wakeWord = null;
    _overlay?.stop();
    _overlay = null;
    _remoteLifecycle = null;
    _remoteAccess?.dispose();
    _remoteAccess = null;
    _logStreaming?.dispose();
    _logStreaming = null;
    _resourceSharing?.dispose();
    _resourceSharing = null;
    _channelApi = null;
    _terminalApi = null;
    api.deviceId = null;
    _testTaskRunner = null;
    _notifications?.dispose();
    _notifications = null;
    _homeOverview?.dispose();
    _homeOverview = null;
    _savedPrompts?.dispose();
    _savedPrompts = null;
    _pluginManager = null;
    _dispatcher = null;
    _chatService = null;
    _taskService = null;
    _scheduleService = null;
    _profileService = null;
    _deviceRepository = null;
    _device = null;

    deviceId = null;
    _initialUserId = null;

    await PushService.unregisterDevice();
    await auth.logout();

    if (!mounted) return;

    setState(() {
      page = 0;
      _initializing = false;
      _initError = null;
      _welcomePending = false;
    });
  }

  // ----------------------------------------------------------------
  // A new account: its name, and the welcome page once
  // ----------------------------------------------------------------

  /// Right after an account was created on this device: saves the name typed on the sign-up page as the display
  /// name (best effort: the account exists either way, and Settings can set it later) and, in the quiet look,
  /// shows "Welcome to PAI" once before Home.
  void _onRegistered(String name) {
    if (name.isNotEmpty) {
      unawaited(
        _accountService
            .updateProfile(displayName: name)
            .then(
              (_) {},
              onError: (Object e) {
                debugPrint('[PaiApp] display name not saved after sign-up: $e');
              },
            ),
      );
    }
    final userId = auth.userId;
    if (userId == null || _appearance.look == AppLook.hud) return;
    unawaited(
      WelcomeOnce.shouldShow(userId).then((show) {
        if (show && mounted) setState(() => _welcomePending = true);
      }),
    );
  }

  /// "Add a device": how to put PAI on another device, with this server's address (Welcome and Devices).
  void _openAddDevice() {
    final context = _navigatorKey.currentContext;
    if (context == null || !context.mounted) return;
    unawaited(AddDevicePage.open(context, serverUrl: AppConfig.baseUrl, email: auth.email));
  }

  void _finishWelcome() {
    final userId = auth.userId;
    if (userId != null) unawaited(WelcomeOnce.markShown(userId));
    setState(() => _welcomePending = false);
  }

  // ----------------------------------------------------------------
  // Server address (Profile > PAI server, and the sign-in screen)
  // ----------------------------------------------------------------

  Widget _serverSection({required bool signedIn}) => ServerSection(
    currentUrl: AppConfig.baseUrl,
    defaultUrl: AppConfig.defaultBaseUrl,
    usingCustom: AppConfig.hasCustomServer,
    signedIn: signedIn,
    onApply: _applyServer,
  );

  /// Saves the new address (null = back to the default) and moves the whole app to it: the WebSocket, the
  /// live task feed and every API client are rebuilt for the new base URL. Tokens belong to a server, so a
  /// signed-in user is signed out first (from the OLD server, so its push registration is removed there).
  Future<void> _applyServer(String? url) async {
    final before = AppConfig.baseUrl;
    await AppConfig.saveServer(url);
    final after = AppConfig.baseUrl;
    if (before == after) return;
    final wasSignedIn = auth.isAuthenticated;
    // Sign out against the old clients, then swap them.
    if (wasSignedIn) await _logout();
    _builtinPlugins.dispose();
    auth = AuthService(baseUrl: after);
    api = ApiClient(baseUrl: after, auth: auth);
    _builtinPlugins = BuiltinPluginsController(api: api);
    _accountService = AccountService(api: api);
    unawaited(_appearance.refresh(api)); // each server has its own look
    if (!mounted) return;
    setState(() {
      _serverNotice = wasSignedIn
          ? 'You were signed out because the server changed to $after. Accounts belong to one server: sign in again with the account you have there.'
          : null;
    });
  }

  // ----------------------------------------------------------------
  // Dispose
  // ----------------------------------------------------------------

  void _onSettingsChanged() {
    if (mounted) setState(() {});
  }

  /// Settings written by [SettingsService.onChanged] under `settings.<key>`; read them back.
  Future<void> _restoreSettings() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final stored = <String, bool>{};
      for (final k in prefs.getKeys()) {
        if (!k.startsWith('settings.')) continue;
        final v = prefs.getBool(k);
        if (v != null) stored[k.substring('settings.'.length)] = v;
      }
      _settingsService.restore(stored);
    } catch (_) {
      // Unreadable store: keep the defaults.
    }
  }

  ThemeMode get _themeMode => _settingsService.darkModeEnabled ? ThemeMode.dark : ThemeMode.light;

  @override
  void dispose() {
    _voiceCall.removeListener(_onVoiceCallChanged);
    _voiceApprovals?.dispose();
    _voiceCall.dispose();
    _settingsService.removeListener(_onSettingsChanged);
    _appearance.removeListener(_onSettingsChanged);
    _appearance.dispose();
    _handoff.dispose();
    _notifications?.dispose();
    _homeOverview?.dispose();
    _savedPrompts?.dispose();
    WidgetsBinding.instance.removeObserver(this);
    _overlay?.stop();
    _stopDocumentIndexing();
    unawaited(_taskEventStream?.dispose() ?? Future<void>.value());
    _taskEventsController.close();
    _testTaskRunner?.dispose();
    _connectionService?.dispose();
    _remoteAccess?.dispose();
    _builtinPlugins.dispose();
    super.dispose();
  }

  // ----------------------------------------------------------------
  // Build
  // ----------------------------------------------------------------

  @override
  Widget build(BuildContext context) {
    // 1. Booting.
    if (_booting) {
      return MaterialApp(
        debugShowCheckedModeBanner: false,
        scrollBehavior: const PaiScrollBehavior(),
        theme: PaiTheme.light(look: _appearance.look),
        darkTheme: PaiTheme.dark(look: _appearance.look),
        themeMode: _themeMode,
        home: const _BootScreen(message: 'Initializing'),
      );
    }

    // 2. Not authenticated.
    if (!auth.isAuthenticated) {
      return MaterialApp(
        debugShowCheckedModeBanner: false,
        scrollBehavior: const PaiScrollBehavior(),
        theme: PaiTheme.light(look: _appearance.look),
        darkTheme: PaiTheme.dark(look: _appearance.look),
        themeMode: _themeMode,
        builder: (_, child) => PaiSnackBarWidth(child: child!),
        home: LoginScreen(
          // A new key per server: the form and its auth service belong to that server.
          key: ValueKey('login-${AppConfig.baseUrl}'),
          auth: auth,
          notice: _serverNotice,
          serverSection: _serverSection(signedIn: false),
          onConnectServer: _applyServer,
          recentServers: AppConfig.recentServers,
          onRegistered: _onRegistered,
          onAuthenticated: () {
            if (!mounted) return;
            setState(() {});
            unawaited(_initialize());
          },
        ),
      );
    }

    // 3. Init error.
    if (_initError != null) {
      return MaterialApp(
        debugShowCheckedModeBanner: false,
        scrollBehavior: const PaiScrollBehavior(),
        theme: PaiTheme.light(look: _appearance.look),
        darkTheme: PaiTheme.dark(look: _appearance.look),
        themeMode: _themeMode,
        home: HudScaffold(
          body: HudErrorState(
            title: 'Failed to connect to PAI',
            message:
                'The assistant could not be reached. Check that the server is running '
                'and that this device can reach it.',
            details: _initError!,
            onRetry: _initialize,
            retryLabel: 'Retry',
          ),
          bottomNavigationBar: SafeArea(
            child: Padding(
              padding: const EdgeInsets.all(PaiSpacing.lg),
              child: Align(
                alignment: Alignment.center,
                heightFactor: 1,
                child: GlowButton(
                  label: 'Sign out',
                  icon: Icons.logout_rounded,
                  variant: GlowVariant.ghost,
                  onPressed: _logout,
                ),
              ),
            ),
          ),
        ),
      );
    }

    // 4. Still initializing.
    //
    // Guard every field that the "full app" section below dereferences
    // with `!`. Previously only `deviceId`, `pluginManager`, and
    // `connectionService` were checked — but `_chatService`,
    // `_taskService`, `_testTaskRunner`, and `_profileService` are also
    // dereferenced with `!`, so a missing assignment in `_initialize()`
    // produced a raw "null check operator" crash instead of the
    // spinner. Better to show "Connecting..." for another frame than to
    // explode.
    if (deviceId == null ||
        _pluginManager == null ||
        _dispatcher == null ||
        _chatService == null ||
        _taskService == null ||
        _scheduleService == null ||
        _profileService == null ||
        _deviceRepository == null ||
        _device == null ||
        _testTaskRunner == null) {
      return MaterialApp(
        debugShowCheckedModeBanner: false,
        scrollBehavior: const PaiScrollBehavior(),
        theme: PaiTheme.light(look: _appearance.look),
        darkTheme: PaiTheme.dark(look: _appearance.look),
        themeMode: _themeMode,
        home: const _BootScreen(message: 'Connecting to PAI'),
      );
    }

    // 5. Full app.
    final homeOverview = _homeOverview ??= HomeOverview(
      loadTasks: _taskService!.getTasks,
      loadSessions: _chatService!.listSessions,
      loadSchedules: _scheduleService!.list,
      live: _taskEventStream,
      deviceRepository: _deviceRepository,
      countWorkingAgents: () async => (await AgentService(
        api: api,
      ).list()).where((a) => a.state == AgentRunState.running || a.state == AgentRunState.waitingUser).length,
      countActiveWatches: () async => (await HttpWatchApi(api).list()).where((w) => w.status == 'active').length,
    )..start();
    final notifications = _notifications ??= _createNotifications(homeOverview);
    final screens = <PaiTab, Widget>{
      PaiTab.home: HomeScreen(
        overview: homeOverview,
        onSubmit: (text) {
          _handoff.submit(text);
          setState(() => page = PaiTab.chat.index);
        },
        onOpenSession: (id) {
          _handoff.openSession(id);
          setState(() => page = PaiTab.chat.index);
        },
        onOpenTasks: () => setState(() => page = PaiTab.tasks.index),
        accountName: auth.email,
        onAttach: (draft) {
          _handoff.attach(draft);
          setState(() => page = PaiTab.chat.index);
        },
        onVoice: () => VoiceScreen.open(_navigatorKey.currentContext!, chat: _chatService!, deviceId: deviceId!),
        devices: () => homeOverview.devices,
        onOpenDevices: () => setState(() => page = PaiTab.devices.index),
        onOpenSchedules: () => setState(() => page = PaiTab.reminders.index),
        availability: PluginAvailability(builtin: _builtinPlugins, manager: _pluginManager),
        onOpenCapabilities: () => setState(() => page = PaiTab.plugins.index),
        savedPrompts: _savedPrompts ??= SavedPromptsController(api: api)..load(),
        onOpenAccount: () => setState(() => page = PaiTab.profile.index),
        notifications: notifications,
        onOpenNotification: (n) => _openNotification(n, homeOverview),
      ),
      PaiTab.chat: ChatScreen(
        service: _chatService!,
        deviceId: deviceId!,
        uploads: HttpDocumentUploadsApi(api),
        handoff: _handoff,
        devices: () => homeOverview.devices,
        skillsAvailable: HttpSkillsApi(api).available,
        integrations: HttpIntegrationsApi(api),
        suggestions: SuggestionApi(api),
        learned: LearnedApi(api),
      ),
      PaiTab.tasks: TasksScreen(
        service: _taskService!,
        live: _taskEventStream,
        deviceName: homeOverview.deviceName,
        links: _links,
      ),
      PaiTab.todo: TodoScreen(
        api: HttpTodoApi(api),
        events: _taskEventsController.stream,
        onTurnOn: () async {
          await _builtinPlugins.load(); // the switch may have been changed elsewhere
          await _builtinPlugins.setEnabled('todo', true);
        },
      ),
      PaiTab.agents: AgentsScreen(
        service: AgentService(api: api),
        deviceId: deviceId,
        onOpenTransfers: _openTransfers,
        transfers: _transferTracker,
        onOpenDocuments: _openDocuments,
        onOpenLiveLog: _openLiveLog,
        onOpenTerminal: _openTerminal,
        onOpenWatches: _openWatches,
      ),
      PaiTab.reminders: SchedulesScreen(
        service: _scheduleService!,
        taskService: _taskService!,
        events: _taskEventsController.stream,
        profileService: _profileService,
        currentDeviceId: deviceId,
      ),
      PaiTab.skills: SkillsScreen(
        api: HttpSkillsApi(api),
        onSchedule: (context, skill) => unawaited(
          openScheduleEditor(
            context,
            service: _scheduleService!,
            profileService: _profileService,
            currentDeviceId: deviceId,
            initialAction: '$kSkillActionPrefix${skill.id}',
            initialTitle: skill.name,
          ),
        ),
        onRun: (message) {
          _handoff.submit(message);
          setState(() => page = PaiTab.chat.index);
        },
      ),
      PaiTab.watches: WatchesScreen(
        api: HttpWatchApi(api),
        channels: _channelApi!,
        devices: () => _deviceRepository?.devices ?? const [],
      ),
      PaiTab.notes: NotesTab(api: HttpNotesApi(api), plugins: _builtinPlugins, links: _links),
      PaiTab.documents: DocumentsScreen(
        api: HttpDocumentUploadsApi(api),
        links: _links,
        // "Ask about it" leaves the question for the user to finish; "Summarize" is a whole request. Both go
        // through the Assistant's normal path (planning, approvals, audit) and name the file for `document.*`.
        onAsk: (doc, request) {
          if (request.trimRight().endsWith(':')) {
            _handoff.fill(request);
          } else {
            _handoff.submit(request);
          }
          setState(() => page = PaiTab.chat.index);
        },
      ),
      PaiTab.transfers: _transferTracker == null
          ? const Center(child: CircularProgressIndicator())
          : TransfersScreen(
              tracker: _transferTracker!,
              devices: () => _deviceRepository?.devices ?? const [],
              thisDeviceId: deviceId,
              policy: _transfers?.policy,
            ),
      PaiTab.devices: DevicesScreen(
        repository: _deviceRepository!,
        overview: homeOverview,
        links: _links,
        onManage: () => setState(() => page = PaiTab.profile.index),
        loadCapabilities: _pluginManager!.capabilitiesOnDevice,
        switches: HttpDeviceSwitchesApi(api),
        // Quiet: the "Add a device" page (install steps, the server address and its QR code). HUD: adding a device
        // (enrolment, a cloud server) lives in Settings → Devices.
        onAddDevice: _appearance.look == AppLook.quiet
            ? _openAddDevice
            : () => setState(() => page = PaiTab.profile.index),
        onStartCloudServer: _cloudServer == null
            ? null
            : () {
                _links.open(const PaiLink(PaiLinkKind.setting, PaiSettingLink.cloudServer));
                setState(() => page = PaiTab.profile.index);
              },
        onOpenTerminal: (d) => _openTerminal(onDevice: d.id),
        terminalPage: _terminalApi == null
            ? null
            : (d, onBack) => QuietTerminal(api: _terminalApi!, device: d, onBack: onBack),
        openLiveLogIn: _channelApi == null
            ? null
            : (ctx, d) => openLiveLog(
                ctx,
                api: _channelApi!,
                devices: () => _deviceRepository?.devices ?? const [],
                thisDeviceId: deviceId,
                initialDeviceId: d.id,
                backLabel: 'Devices',
              ),
        onOpenLiveLog: (d) => _openLiveLog(onDevice: d.id),
        onOpenCapabilities: (_) => setState(() => page = PaiTab.plugins.index),
      ),
      PaiTab.plugins: PluginsScreen(
        manager: _pluginManager!,
        deviceRepository: _deviceRepository!,
        thisDevice: _device,
        builtinPlugins: _builtinPlugins,
        onRefreshDevices: _refreshDevicesAfterConnect,
        integrations: HttpIntegrationsApi(api),
      ),
      PaiTab.profile: ProfileScreen(
        service: _profileService!,
        settings: _settingsService,
        currentDeviceId: deviceId,
        remoteAccess: _remoteAccess,
        logStreaming: _logStreaming,
        resourceSharing: _resourceSharing,
        account: _accountService,
        onLogout: _logout,
        serverSection: _serverSection(signedIn: true),
        deviceRepository: _deviceRepository,
        cloudServer: _cloudServer,
        links: _links,
      ),
      if (kDebugMode) PaiTab.test: TestTaskScreen(pluginManager: _pluginManager!, runner: _testTaskRunner!),
    };
    assert(listEquals(screens.keys.toList(), PaiTab.visible), 'every visible tab needs a screen, in tab order');
    final tabs = screens.keys.toList();
    final search = PaiSearch(
      tasks: () => homeOverview.allTasks,
      devices: () => homeOverview.devices,
      // A switched-off Notes plugin answers 403; the search then just finds no notes.
      notes: () => HttpNotesApi(api).list(),
      documents: () => HttpDocumentUploadsApi(api).list(),
      pages: [for (final t in tabs) t.destination.label],
      searchDevices: true,
      onOpen: (r) {
        // A result opens its item in the tab that shows it (PaiLinks); "search files on your devices" is a normal
        // request to the Assistant, so planning and approvals are exactly as if it had been typed.
        switch (r.kind) {
          case PaiSearchKind.task:
            _links.open(PaiLink(PaiLinkKind.task, r.id));
          case PaiSearchKind.note:
            _links.open(PaiLink(PaiLinkKind.note, r.id));
          case PaiSearchKind.file:
            _links.open(PaiLink(PaiLinkKind.document, r.id));
          case PaiSearchKind.device:
            _links.open(PaiLink(PaiLinkKind.device, r.id));
          case PaiSearchKind.deviceFiles:
            _handoff.submit("Find files matching '${r.id}' on my devices");
          case PaiSearchKind.page:
            break;
        }
        setState(
          () => page = switch (r.kind) {
            PaiSearchKind.task => PaiTab.tasks.index,
            PaiSearchKind.note => PaiTab.notes.index,
            PaiSearchKind.file => PaiTab.documents.index,
            PaiSearchKind.device => PaiTab.devices.index,
            PaiSearchKind.deviceFiles => PaiTab.chat.index,
            PaiSearchKind.page => tabs[int.parse(r.id)].index,
          },
        );
      },
    );
    // Capture once; keep stable across frames.
    final appKey = _initialUserId ??= auth.userId;
    return MaterialApp(
      scrollBehavior: const PaiScrollBehavior(),
      // When the user changes, Flutter sees a different key → destroys the
      // old widget tree (calling dispose on ChatScreen, etc.) and builds
      // fresh. Without this, IndexedStack keeps the old user's ChatScreen
      // (and its messages, sessions, status WS) alive across logins.
      key: ValueKey('app-${appKey ?? "anon"}'),
      navigatorKey: _navigatorKey,
      debugShowCheckedModeBanner: false,
      // Above the navigator, so the running voice call's bubble floats over every screen.
      builder: (context, child) => VoiceCallScope(
        call: _voiceCall,
        child: VoiceCallBubbleLayer(
          call: _voiceCall,
          onOpen: () => unawaited(_openVoiceFromOverlay()),
          child: PaiSnackBarWidth(child: child ?? const SizedBox.shrink()),
        ),
      ),
      theme: PaiTheme.light(look: _appearance.look),
      darkTheme: PaiTheme.dark(look: _appearance.look),
      themeMode: _themeMode,
      // Rebuilt when the overview changes, so Activity's count of requests waiting for approval stays current.
      home: _welcomePending
          ? WelcomeScreen(serverUrl: AppConfig.baseUrl, onDone: _finishWelcome, onAddDevice: _openAddDevice)
          : ListenableBuilder(
              listenable: homeOverview,
              builder: (context, body) {
                final waiting = homeOverview.activeTasks.where((t) => t.confirmation != null).length;
                return PaiShell(
                  index: page,
                  onSelect: (i) => setState(() => page = i),
                  onSignOut: _logout,
                  onHelp: () => HelpScreen.open(_navigatorKey.currentContext!),
                  accountName: auth.email,
                  search: search,
                  body: body!,
                  destinations: [
                    for (final tab in screens.keys)
                      switch (tab) {
                        PaiTab.tasks => tab.destination.withBadge(waiting),
                        // The phone's More page shows a status beside these (the mockup's "1 working", "4", "1 active").
                        PaiTab.agents => tab.destination.withDetail(
                          (homeOverview.workingAgents ?? 0) > 0 ? '${homeOverview.workingAgents} working' : null,
                        ),
                        PaiTab.reminders => tab.destination.withDetail(
                          homeOverview.enabledSchedules > 0 ? '${homeOverview.enabledSchedules}' : null,
                        ),
                        PaiTab.watches => tab.destination.withDetail(
                          (homeOverview.activeWatches ?? 0) > 0 ? '${homeOverview.activeWatches}' : null,
                        ),
                        PaiTab.transfers => tab.destination.withDetail(
                          (_transferTracker?.activeCount ?? 0) > 0 ? '${_transferTracker!.activeCount} active' : null,
                        ),
                        PaiTab.plugins => tab.destination.withDetail(
                          (_pluginManager?.plugins.isEmpty ?? true)
                              ? null
                              : '${_pluginManager!.plugins.length} plugins',
                        ),
                        _ => tab.destination,
                      },
                  ],
                );
              },
              child: _withOfflineBanner(PaiTabSwitcher(index: page, children: screens.values.toList())),
            ),
    );
  }

  /// Opens what a notification is about: the approval dialog, the task (a request opens its first acting step), the
  /// device, or the watches / agents / transfers / capabilities page. Opening never approves anything.
  void _openNotification(PaiNotification n, HomeOverview overview) {
    var taskId = n.taskId;
    final rid = n.requestId;
    if (taskId == null && rid != null) taskId = overview.allTasks.where((t) => t.requestId == rid).firstOrNull?.id;
    final PaiTab tab;
    switch (n.kind) {
      case PaiNotificationKind.approval:
        if (taskId != null) _links.open(PaiLink(PaiLinkKind.approval, taskId));
        tab = PaiTab.tasks;
      case PaiNotificationKind.finished || PaiNotificationKind.failed:
        if (taskId != null) _links.open(PaiLink(PaiLinkKind.task, taskId));
        tab = PaiTab.tasks;
      case PaiNotificationKind.deviceOffline || PaiNotificationKind.deviceOnline:
        final device = n.deviceId;
        if (device != null) _links.open(PaiLink(PaiLinkKind.device, device));
        tab = PaiTab.devices;
      case PaiNotificationKind.watch:
        tab = PaiTab.watches;
      case PaiNotificationKind.agent:
        tab = PaiTab.agents;
      case PaiNotificationKind.transfer:
        tab = PaiTab.transfers;
      case PaiNotificationKind.schedule:
        tab = PaiTab.reminders;
      case PaiNotificationKind.plugin:
        tab = PaiTab.plugins;
      case PaiNotificationKind.suggestion:
        tab = PaiTab.chat;
    }
    setState(() => page = tab.index);
  }

  /// The notifications built from [overview], with the "read" time kept in this device's preferences.
  PaiNotifications _createNotifications(HomeOverview overview) {
    final feed = PaiNotifications(
      overview: overview,
      server: HttpNotificationFeedApi(api),
      saveReadAt: (at) async =>
          (await SharedPreferences.getInstance()).setString(_notificationsReadKey, at.toUtc().toIso8601String()),
    );
    SharedPreferences.getInstance().then((prefs) {
      final raw = prefs.getString(_notificationsReadKey);
      feed.restoreReadAt(raw == null ? null : DateTime.tryParse(raw));
    }).ignore();
    return feed;
  }

  /// The quiet look's "Can't reach your PAI server" banner above every tab's page (nothing in the HUD look).
  Widget _withOfflineBanner(Widget tabs) {
    final connection = _connectionService;
    if (connection == null) return tabs;
    return Column(
      children: [
        QuietOfflineBanner(
          state: connection.stateListenable,
          lastConnectedAt: () => connection.lastConnectedAt,
          onRetry: connection.retryNow,
        ),
        Expanded(child: tabs),
      ],
    );
  }
}

/// Full-screen "initializing / connecting" state: the orb thinking, with a label.
class _BootScreen extends StatelessWidget {
  const _BootScreen({required this.message});
  final String message;

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) {
      return QuietBootScreen(
        message: switch (message) {
          'Initializing' => 'Starting PAI…',
          'Connecting to PAI' => 'Connecting to your PAI server…',
          _ => message,
        },
      );
    }
    final scheme = Theme.of(context).colorScheme;
    return HudScaffold(
      body: Center(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            const ArcReactorOrb(state: OrbState.thinking, size: 180),
            const SizedBox(height: PaiSpacing.xl),
            Text(
              message.toUpperCase(),
              style: Theme.of(context).textTheme.titleMedium?.copyWith(color: scheme.primary, letterSpacing: 4),
            ),
          ],
        ),
      ),
    );
  }
}

/// Shows a background voice turn in the accessibility panel and, always, in the service notification.
class _PanelHud implements VoiceHud {
  _PanelHud(this._overlay, this._background);
  final OverlayController? _overlay;
  final WakeBackground? _background;

  static String _text(String phase) => switch (phase) {
    'thinking' => 'PAI is thinking…',
    'speaking' => 'PAI is speaking…',
    _ => 'PAI is listening…',
  };

  @override
  Future<void> show(String phase, String heard) async {
    await _overlay?.showVoice(phase, heard);
    await _background?.update(_text(phase));
  }

  @override
  Future<void> hide() async {
    await _overlay?.clearVoice();
    await _background?.update('Listening for your wake word');
  }
}
