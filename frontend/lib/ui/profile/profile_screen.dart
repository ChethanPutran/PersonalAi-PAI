import 'package:flutter/material.dart';
import 'package:pai_mobile/device/repositories/device_repository.dart';
import 'package:pai_mobile/models/device.dart';

import '../../channels/log_streaming.dart';
import '../../device/resource_sharing.dart';
import '../../cloud_server/cloud_server.dart';
import '../../device/remote_access.dart';
import '../../models/user.dart';
import '../../profile/account_service.dart';
import '../../profile/profile_service.dart';
import '../../profile/settings_service.dart';
import '../../updates/update_service.dart';
import '../../updates/updates_screen.dart';
import '../help/help_screen.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import 'account_sections.dart';
import 'cloud_server_section.dart';
import 'wake_word_section.dart';
import '../../services/voice/wake/openwakeword_detector.dart';
import '../../services/voice/wake_word.dart';

class ProfileScreen extends StatefulWidget {
  final ProfileService service;
  final SettingsService settings;
  final String? currentDeviceId;
  final Future<void> Function() onLogout;

  /// This device's remote-access switches. When null the "Remote access" section is hidden.
  final RemoteAccessController? remoteAccess;

  /// This device's "Allow log streaming" switch (live logs). When null the switch is hidden.
  final LogStreamingController? logStreaming;
  final ResourceSharingController? resourceSharing;

  /// Editable "About you", "This device" name and "Personalization" sections. When null they are hidden.
  final AccountService? account;

  /// The "PAI server" editor. Shown even when the profile cannot load (a wrong address is the usual reason).
  final Widget? serverSection;

  /// Live device presence (online/offline pushed by the server). When null the list only changes on load/refresh.
  final DeviceRepository? deviceRepository;

  /// The user's PAI-managed cloud server (Devices tab). When null the section is hidden.
  final CloudServerController? cloudServer;

  const ProfileScreen({
    super.key,
    required this.service,
    required this.settings,
    required this.onLogout,
    this.currentDeviceId,
    this.remoteAccess,
    this.logStreaming,
    this.resourceSharing,
    this.account,
    this.serverSection,
    this.deviceRepository,
    this.cloudServer,
  });

  @override
  State<ProfileScreen> createState() => _ProfileScreenState();
}

class _ProfileScreenState extends State<ProfileScreen> {
  late _ProfileTab _tab = widget.account != null ? _ProfileTab.personal : _ProfileTab.preferences;
  UserProfile? _profile;
  List<DeviceInfo> _devices = const [];
  bool _loading = true;
  String? _error;

  @override
  void initState() {
    super.initState();
    widget.settings.addListener(_onSettings);
    widget.deviceRepository?.addListener(_onPresence);
    widget.cloudServer?.addListener(_onCloudServer);
    _cloudDeviceId = widget.cloudServer?.server?.deviceId;
    UpdateService.instance.start(
      api: widget.service.api,
    ); // app updates: background checks (Android)
    _load();
  }

  String? _cloudDeviceId;

  /// The cloud server appeared or was removed: its device entry comes or goes, so reload the list quietly.
  void _onCloudServer() {
    final id = widget.cloudServer?.server?.deviceId;
    if (id == _cloudDeviceId) return;
    _cloudDeviceId = id;
    if (mounted && _profile != null) _onDeviceRenamed('');
  }

  /// A device went online/offline: copy the live status onto our list (names, versions etc. stay as loaded).
  void _onPresence() {
    final repo = widget.deviceRepository;
    if (repo == null || !mounted || _devices.isEmpty) return;
    var changed = false;
    final next = [
      for (final d in _devices)
        () {
          final live = repo.getDevice(d.id);
          if (live == null || live.connected == d.connected) return d;
          changed = true;
          return d.copyWith(connected: live.connected, status: live.status);
        }(),
    ];
    if (changed) setState(() => _devices = next);
  }

  @override
  void didUpdateWidget(covariant ProfileScreen oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.service != widget.service)
      UpdateService.instance.attachApi(widget.service.api);
  }

  @override
  void dispose() {
    widget.settings.removeListener(_onSettings);
    widget.deviceRepository?.removeListener(_onPresence);
    widget.cloudServer?.removeListener(_onCloudServer);
    super.dispose();
  }

  void _onSettings() {
    if (mounted) setState(() {});
  }

  Future<void> _load() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      // Sequential: /auth/me gives us the user_id that
      // /devices/list/{user_id} needs.
      final profile = await widget.service.getProfile();
      final devices = await widget.service.getDevices(
        userId: profile.id,
        currentDeviceId: widget.currentDeviceId,
      );
      if (!mounted) return;
      setState(() {
        _profile = profile;
        _devices = devices;
        _loading = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _error = e.toString();
        _loading = false;
      });
    }
  }

  DeviceInfo? get _thisDevice {
    final id = widget.currentDeviceId;
    if (id == null) return null;
    for (final d in _devices) {
      if (d.id == id) return d;
    }
    return null;
  }

  /// The name was saved: refresh the device list quietly (no skeleton) so the new name shows below.
  Future<void> _onDeviceRenamed(String name) async {
    final p = _profile;
    if (p == null) return;
    try {
      final devices = await widget.service.getDevices(
        userId: p.id,
        currentDeviceId: widget.currentDeviceId,
      );
      if (mounted) setState(() => _devices = devices);
    } catch (_) {
      /* the saved name is already on the server; the list refreshes on the next pull */
    }
  }

  // ---------------------------------------------------------------
  // Actions
  // ---------------------------------------------------------------

  Future<void> _confirm({
    required String title,
    required String message,
    required String confirmLabel,
    required Future<void> Function() action,
    bool destructive = false,
  }) async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: Text(title),
        content: Text(message),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: const Text('Cancel'),
          ),
          FilledButton(
            style: destructive
                ? FilledButton.styleFrom(
                    backgroundColor: Theme.of(ctx).colorScheme.error,
                  )
                : null,
            onPressed: () => Navigator.pop(ctx, true),
            child: Text(confirmLabel),
          ),
        ],
      ),
    );
    if (ok != true) return;
    try {
      await action();
      await _load();
    } catch (e) {
      if (!mounted) return;
      _snack('Action failed: $e');
    }
  }

  void _snack(String msg) {
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(msg)));
  }

  // ---------------------------------------------------------------
  // Build
  // ---------------------------------------------------------------

  @override
  Widget build(BuildContext context) {
    return HudScaffold(
      appBar: HudAppBar(
        title: 'Profile',
        automaticallyImplyLeading: false,
        actions: [
          HudIconButton(
            icon: Icons.refresh,
            tooltip: 'Refresh',
            onPressed: _loading ? null : _load,
          ),
          const SizedBox(width: 8),
        ],
      ),
      body: RefreshIndicator(onRefresh: _load, notificationPredicate: (_) => true, child: _buildBody()),
    );
  }

  Widget _buildBody() {
    if (_loading) {
      return const HudSkeletonList(count: 3);
    }
    if (_error != null) {
      return LayoutBuilder(
        builder: (context, box) => ListView(
          children: [
            SizedBox(
              height: widget.serverSection == null
                  ? box.maxHeight
                  : box.maxHeight * 0.5,
              child: HudErrorState(
                title: 'Failed to load profile',
                details: _error,
                onRetry: _load,
              ),
            ),
            if (widget.serverSection != null) ...[
              _SectionHeader('PAI server'),
              widget.serverSection!,
              const SizedBox(height: PaiSpacing.xl),
            ],
          ],
        ),
      );
    }

    return Align(
      alignment: Alignment.topCenter,
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 860),
        child: Column(
          children: [
            if (_profile != null) _ProfileHeader(profile: _profile!),
            _ProfileTabBar(
              tabs: _tabs,
              selected: _tab,
              onSelect: (t) => setState(() => _tab = t),
            ),
            Expanded(
              child: ListView(
                key: PageStorageKey('profile-tab-${_tab.name}'),
                children: [..._tabContent(_tab), const SizedBox(height: 32)],
              ),
            ),
          ],
        ),
      ),
    );
  }

  List<_ProfileTab> get _tabs => [
    if (widget.account != null) _ProfileTab.personal,
    _ProfileTab.preferences,
    _ProfileTab.devices,
    _ProfileTab.security,
  ];

  List<Widget> _tabContent(_ProfileTab tab) {
    switch (tab) {
      case _ProfileTab.personal:
        return [
          if (widget.account != null) ...[
            _CollapsibleSection(
              title: 'About you',
              children: [AboutYouSection(service: widget.account!)],
            ),
            if (_thisDevice != null)
              _CollapsibleSection(
                title: 'This device',
                children: [
                  DeviceNameSection(
                    key: ValueKey('device-name-${_thisDevice!.id}'),
                    service: widget.account!,
                    deviceId: _thisDevice!.id,
                    initialName: _thisDevice!.name,
                    onRenamed: _onDeviceRenamed,
                  ),
                ],
              ),
            _CollapsibleSection(
              title: 'Personalization',
              children: [PersonalizationSection(service: widget.account!)],
            ),
          ],
        ];
      case _ProfileTab.preferences:
        return [
          _CollapsibleSection(
            title: 'Wake word',
            children: [WakeWordSection(
              service: WakeWordService(widget.service.api),
              listeningSupported: OpenWakeWordDetector.platformSupported,
            )],
          ),
          _CollapsibleSection(
            title: 'Settings',
            children: [
              Padding(
                padding: const EdgeInsets.symmetric(horizontal: PaiSpacing.lg),
                child: HudPanel(
                  brackets: false,
                  padding: const EdgeInsets.symmetric(vertical: PaiSpacing.xs),
                  child: Column(
                    children: [
                      SwitchListTile(
                        key: const ValueKey('dark-mode-switch'),
                        secondary: const Icon(Icons.dark_mode_outlined),
                        title: const Text('Dark mode'),
                        subtitle: const Text('Off uses the light theme'),
                        value: widget.settings.darkModeEnabled,
                        onChanged: widget.settings.setDarkModeEnabled,
                      ),
                      const Divider(),
                      SwitchListTile(
                        secondary: const Icon(Icons.notifications_outlined),
                        title: const Text('Notifications'),
                        subtitle: const Text('Push alerts for task events'),
                        value: widget.settings.notificationsEnabled,
                        onChanged: widget.settings.setNotificationsEnabled,
                      ),
                      const Divider(),
                      SwitchListTile(
                        secondary: const Icon(Icons.sync),
                        title: const Text('Auto-sync'),
                        subtitle: const Text(
                          'Keep plugins and sessions in sync',
                        ),
                        value: widget.settings.autoSyncEnabled,
                        onChanged: widget.settings.setAutoSyncEnabled,
                      ),
                      const Divider(),
                      SwitchListTile(
                        secondary: const Icon(Icons.location_on_outlined),
                        title: const Text('Background location'),
                        subtitle: const Text(
                          'Allow location-aware capabilities',
                        ),
                        value: widget.settings.backgroundLocationEnabled,
                        onChanged: widget.settings.setBackgroundLocationEnabled,
                      ),
                      const Divider(),
                      ListTile(
                        key: const Key('open-help'),
                        leading: const Icon(Icons.help_outline),
                        title: const Text('Help'),
                        subtitle: const Text('What you can ask PAI'),
                        trailing: const Icon(Icons.chevron_right),
                        onTap: () => HelpScreen.open(context),
                      ),
                      if (UpdateService.supported) ...[
                        const Divider(),
                        ListTile(
                          leading: const Icon(Icons.system_update_outlined),
                          title: const Text('App updates'),
                          subtitle: const Text('Check for a new PAI version'),
                          trailing: const Icon(Icons.chevron_right),
                          onTap: () =>
                              openUpdatesScreen(context, widget.service.api),
                        ),
                      ],
                    ],
                  ),
                ),
              ),
            ],
          ),
        ];
      case _ProfileTab.devices:
        return [
          if (widget.cloudServer != null)
            _CollapsibleSection(
              title: 'Cloud server',
              children: [CloudServerSection(controller: widget.cloudServer!)],
            ),
          _CollapsibleSection(
            title: 'My Devices (${_devices.length})',
            children: [
              if (_devices.isEmpty)
                Padding(
                  padding: EdgeInsets.fromLTRB(16, 0, 16, 16),
                  child: Text(
                    'No devices registered to this account.',
                    style: TextStyle(color: context.pai.muted),
                  ),
                )
              else
                ..._devices.map(
                  (d) => _DeviceTile(
                    device: d,
                    settings: widget.settings,
                    onDisconnect: (!d.isCurrent && d.connected)
                        ? () => _confirm(
                            title: 'Disconnect device?',
                            message:
                                '"${d.name}" will be signed out of the live '
                                'WebSocket. The device stays registered and '
                                'can reconnect later.',
                            confirmLabel: 'Disconnect',
                            action: () => widget.service.disconnectDevice(d.id),
                          )
                        : null,
                    isCloudServer: d.id == widget.cloudServer?.server?.deviceId,
                    onRemove: (!d.isCurrent && d.id != widget.cloudServer?.server?.deviceId)
                        ? () => _confirm(
                            title: 'Remove device?',
                            message:
                                '"${d.name}" will be permanently unregistered '
                                'from this account. If the app is still running '
                                'on it, it will re-register under a new id on '
                                'next launch.',
                            confirmLabel: 'Remove',
                            destructive: true,
                            action: () async {
                              await widget.service.removeDevice(d.id);
                              await widget.settings.forgetDevice(d.id);
                            },
                          )
                        : null,
                  ),
                ),
            ],
          ),
        ];
      case _ProfileTab.security:
        return [
          if (widget.remoteAccess != null)
            _CollapsibleSection(
              title: 'Remote access',
              children: [
                Padding(
                  padding: const EdgeInsets.symmetric(
                    horizontal: PaiSpacing.lg,
                  ),
                  child: HudPanel(
                    brackets: false,
                    padding: const EdgeInsets.symmetric(
                      vertical: PaiSpacing.xs,
                    ),
                    child: _RemoteAccessSwitches(
                      controller: widget.remoteAccess!,
                      logStreaming: widget.logStreaming,
                      resourceSharing: widget.resourceSharing,
                    ),
                  ),
                ),
              ],
            ),
          if (widget.serverSection != null)
            _CollapsibleSection(
              title: 'PAI server',
              children: [widget.serverSection!],
            ),
          const SizedBox(height: PaiSpacing.xl),
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: PaiSpacing.lg),
            child: GlowButton(
              label: 'Sign out',
              icon: Icons.logout,
              variant: GlowVariant.danger,
              expanded: true,
              onPressed: () => _confirm(
                title: 'Sign out?',
                message: 'You will need to sign in again to use PAI.',
                confirmLabel: 'Sign out',
                destructive: true,
                action: widget.onLogout,
              ),
            ),
          ),
        ];
    }
  }
}

enum _ProfileTab {
  personal('Personal info', Icons.person_outline),
  preferences('Preferences', Icons.tune),
  devices('Devices', Icons.devices_other_outlined),
  security('Security', Icons.shield_outlined);

  const _ProfileTab(this.label, this.icon);
  final String label;
  final IconData icon;
}

/// Tabs along the top of the profile page: one section group at a time instead of one long scroll.
class _ProfileTabBar extends StatelessWidget {
  const _ProfileTabBar({
    required this.tabs,
    required this.selected,
    required this.onSelect,
  });
  final List<_ProfileTab> tabs;
  final _ProfileTab selected;
  final ValueChanged<_ProfileTab> onSelect;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return SizedBox(
      height: 48,
      child: ListView(
        scrollDirection: Axis.horizontal,
        padding: const EdgeInsets.symmetric(horizontal: PaiSpacing.md),
        children: [
          for (final t in tabs)
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 6),
              child: ChoiceChip(
                key: ValueKey('profile-tab-chip-${t.name}'),
                avatar: Icon(
                  t.icon,
                  size: 16,
                  color: t == selected
                      ? scheme.onPrimary
                      : scheme.onSurfaceVariant,
                ),
                label: Text(t.label),
                selected: t == selected,
                showCheckmark: false,
                onSelected: (_) => onSelect(t),
              ),
            ),
        ],
      ),
    );
  }
}

/// A section whose header can be tapped to fold it away, so a tall form never traps the screen.
class _CollapsibleSection extends StatefulWidget {
  const _CollapsibleSection({required this.title, required this.children});
  final String title;
  final List<Widget> children;

  @override
  State<_CollapsibleSection> createState() => _CollapsibleSectionState();
}

class _CollapsibleSectionState extends State<_CollapsibleSection> {
  bool _open = true;

  @override
  Widget build(BuildContext context) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        InkWell(
          key: ValueKey('section-toggle-${widget.title}'),
          onTap: () => setState(() => _open = !_open),
          child: Row(
            children: [
              Expanded(child: _SectionHeader(widget.title)),
              Padding(
                padding: const EdgeInsets.only(right: PaiSpacing.lg),
                child: AnimatedRotation(
                  turns: _open ? 0 : -0.25,
                  duration: const Duration(milliseconds: 150),
                  child: const Icon(Icons.expand_more),
                ),
              ),
            ],
          ),
        ),
        AnimatedSize(
          duration: const Duration(milliseconds: 150),
          alignment: Alignment.topCenter,
          child: _open
              ? Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: widget.children,
                )
              : const SizedBox(width: double.infinity),
        ),
      ],
    );
  }
}

// -----------------------------------------------------------------
// Sub-widgets
// -----------------------------------------------------------------

class _SectionHeader extends StatelessWidget {
  final String title;
  const _SectionHeader(this.title);

  @override
  Widget build(BuildContext context) => HudSectionHeader(title);
}

class _ProfileHeader extends StatelessWidget {
  final UserProfile profile;
  const _ProfileHeader({required this.profile});

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Padding(
      padding: const EdgeInsets.fromLTRB(
        PaiSpacing.lg,
        PaiSpacing.lg,
        PaiSpacing.lg,
        0,
      ),
      child: HudPanel(
        blur: true,
        padding: const EdgeInsets.all(PaiSpacing.lg),
        child: Row(
          children: [
            Container(
              width: 68,
              height: 68,
              alignment: Alignment.center,
              decoration: BoxDecoration(
                shape: BoxShape.circle,
                color: theme.colorScheme.primaryContainer,
                border: Border.all(
                  color: theme.colorScheme.primary.withValues(alpha: 0.8),
                  width: 1.5,
                ),
                boxShadow: [
                  BoxShadow(
                    color: theme.colorScheme.primary.withValues(alpha: 0.3),
                    blurRadius: 18,
                    spreadRadius: -2,
                  ),
                ],
              ),
              child: Text(
                profile.initials,
                style: TextStyle(
                  fontFamily: PaiFonts.display,
                  fontSize: 24,
                  fontWeight: FontWeight.w700,
                  color: theme.colorScheme.primary,
                ),
              ),
            ),
            const SizedBox(width: PaiSpacing.lg),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    profile.email,
                    style: theme.textTheme.titleMedium,
                    overflow: TextOverflow.ellipsis,
                  ),
                  const SizedBox(height: 6),
                  Wrap(
                    spacing: 8,
                    runSpacing: 4,
                    crossAxisAlignment: WrapCrossAlignment.center,
                    children: [
                      if (profile.isAdmin)
                        Container(
                          padding: const EdgeInsets.symmetric(
                            horizontal: 8,
                            vertical: 2,
                          ),
                          decoration: BoxDecoration(
                            color: PaiColors.amber.withValues(alpha: 0.12),
                            borderRadius: BorderRadius.circular(4),
                            border: Border.all(
                              color: PaiColors.amber.withValues(alpha: 0.6),
                            ),
                          ),
                          child: Text(
                            'ADMIN',
                            style: theme.textTheme.labelSmall?.copyWith(
                              color: PaiColors.amber,
                              letterSpacing: 1.6,
                            ),
                          ),
                        ),
                      if (profile.createdAt != null)
                        Text(
                          'Member since ${_fmtDate(profile.createdAt!)}',
                          style: theme.textTheme.bodySmall,
                        ),
                    ],
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }

  String _fmtDate(DateTime d) {
    const months = [
      'Jan',
      'Feb',
      'Mar',
      'Apr',
      'May',
      'Jun',
      'Jul',
      'Aug',
      'Sep',
      'Oct',
      'Nov',
      'Dec',
    ];
    return '${months[d.month - 1]} ${d.year}';
  }
}

/// One device row with an expandable settings panel.
///
/// Actions are driven entirely by the callbacks: if `onDisconnect` /
/// `onRemove` are null, the corresponding button is hidden. No extra
/// permission flag is needed — the parent decides who can manage what.
class _DeviceTile extends StatefulWidget {
  final DeviceInfo device;
  final SettingsService settings;
  final VoidCallback? onDisconnect;
  final VoidCallback? onRemove;

  /// This device is the user's PAI-managed cloud server: it is removed from the Cloud server card (which
  /// says that its files go too), never as a plain device.
  final bool isCloudServer;

  const _DeviceTile({
    required this.device,
    required this.settings,
    this.onDisconnect,
    this.onRemove,
    this.isCloudServer = false,
  });

  @override
  State<_DeviceTile> createState() => _DeviceTileState();
}

class _DeviceTileState extends State<_DeviceTile> {
  bool _expanded = false;

  @override
  Widget build(BuildContext context) {
    final d = widget.device;
    final theme = Theme.of(context);
    final hasActions = widget.onDisconnect != null || widget.onRemove != null;

    return Padding(
      padding: const EdgeInsets.symmetric(
        horizontal: PaiSpacing.lg,
        vertical: PaiSpacing.xs + 2,
      ),
      child: HudPanel(
        brackets: false,
        padding: EdgeInsets.zero,
        accent: d.isCurrent ? theme.colorScheme.primary : null,
        selected: d.isCurrent,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            InkWell(
              onTap: () => setState(() => _expanded = !_expanded),
              child: Padding(
                padding: const EdgeInsets.fromLTRB(16, 12, 8, 12),
                child: Row(
                  children: [
                    _deviceIcon(d, theme),
                    const SizedBox(width: 12),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Row(
                            children: [
                              Flexible(
                                child: Text(
                                  d.name,
                                  style: theme.textTheme.titleMedium,
                                  overflow: TextOverflow.ellipsis,
                                ),
                              ),
                              const SizedBox(width: 8),
                              StatusChip(
                                status: d.connected
                                    ? HudStatus.online
                                    : HudStatus.offline,
                                compact: true,
                              ),
                              if (widget.isCloudServer) ...[
                                const SizedBox(width: 8),
                                Icon(Icons.cloud_outlined, size: 16, color: theme.colorScheme.primary),
                              ],
                              if (d.isCurrent) ...[
                                const SizedBox(width: 8),
                                Container(
                                  padding: const EdgeInsets.symmetric(
                                    horizontal: 6,
                                    vertical: 1,
                                  ),
                                  decoration: BoxDecoration(
                                    color: theme.colorScheme.primaryContainer,
                                    borderRadius: BorderRadius.circular(4),
                                  ),
                                  child: Text(
                                    'THIS DEVICE',
                                    style: theme.textTheme.labelSmall?.copyWith(
                                      fontSize: 10.5,
                                      letterSpacing: 1.2,
                                      color: theme.colorScheme.primary,
                                    ),
                                  ),
                                ),
                              ],
                            ],
                          ),
                          const SizedBox(height: 2),
                          Text(
                            [
                              if (d.subtitleParts.isNotEmpty) d.subtitleParts,
                              d.lastSeenLabel,
                            ].join(' · '),
                            style: theme.textTheme.bodySmall,
                          ),
                        ],
                      ),
                    ),
                    Icon(
                      _expanded ? Icons.expand_less : Icons.expand_more,
                      color: theme.colorScheme.outline,
                    ),
                  ],
                ),
              ),
            ),
            if (_expanded)
              Container(
                color: theme.colorScheme.surfaceContainerHighest.withValues(
                  alpha: 0.3,
                ),
                padding: const EdgeInsets.fromLTRB(16, 4, 16, 8),
                child: Column(
                  children: [
                    SwitchListTile.adaptive(
                      contentPadding: EdgeInsets.zero,
                      dense: true,
                      title: const Text('Notifications'),
                      value: widget.settings.getDeviceNotifications(d.id),
                      onChanged: (v) =>
                          widget.settings.setDeviceNotifications(d.id, v),
                    ),
                    SwitchListTile.adaptive(
                      contentPadding: EdgeInsets.zero,
                      dense: true,
                      title: const Text('Auto-connect on startup'),
                      value: widget.settings.getDeviceAutoConnect(d.id),
                      onChanged: (v) =>
                          widget.settings.setDeviceAutoConnect(d.id, v),
                    ),
                    if (hasActions) ...[
                      const SizedBox(height: 4),
                      Row(
                        mainAxisAlignment: MainAxisAlignment.end,
                        children: [
                          if (widget.onDisconnect != null)
                            TextButton.icon(
                              onPressed: widget.onDisconnect,
                              icon: const Icon(Icons.link_off, size: 18),
                              label: const Text('Disconnect'),
                            ),
                          if (widget.onRemove != null)
                            TextButton.icon(
                              onPressed: widget.onRemove,
                              icon: Icon(
                                Icons.delete_outline,
                                size: 18,
                                color: theme.colorScheme.error,
                              ),
                              label: Text(
                                'Remove',
                                style: TextStyle(
                                  color: theme.colorScheme.error,
                                ),
                              ),
                            ),
                        ],
                      ),
                    ],
                  ],
                ),
              ),
          ],
        ),
      ),
    );
  }

  Widget _deviceIcon(DeviceInfo d, ThemeData theme) {
    final p = d.platform.toLowerCase();
    IconData icon;
    if (p.contains('ios') || p.contains('android')) {
      icon = Icons.smartphone;
    } else if (p.contains('macos') ||
        p.contains('windows') ||
        p.contains('linux')) {
      icon = Icons.laptop;
    } else if (d.deviceType.toLowerCase().contains('mobile')) {
      icon = Icons.smartphone;
    } else {
      icon = Icons.devices_other;
    }

    return Container(
      width: 40,
      height: 40,
      decoration: BoxDecoration(
        color: d.connected
            ? theme.colorScheme.primaryContainer
            : theme.colorScheme.surfaceContainerHighest,
        borderRadius: BorderRadius.circular(10),
      ),
      child: Icon(
        icon,
        color: d.connected
            ? theme.colorScheme.onPrimaryContainer
            : theme.colorScheme.outline,
        size: 22,
      ),
    );
  }
}

/// The two switches that decide what your OTHER devices (and the web, schedules, agents) may do to
/// THIS device. Both are off until you turn them on here; the device enforces them itself.
class _RemoteAccessSwitches extends StatelessWidget {
  final RemoteAccessController controller;
  final LogStreamingController? logStreaming;
  final ResourceSharingController? resourceSharing;
  const _RemoteAccessSwitches({required this.controller, this.logStreaming, this.resourceSharing});

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: controller,
      builder: (context, _) {
        final enabled = !controller.saving;
        return Column(
          children: [
            SwitchListTile(
              key: const ValueKey('remote-install-switch'),
              secondary: const Icon(Icons.download_for_offline_outlined),
              title: const Text('Allow remote plugin install'),
              subtitle: const Text(
                'Let your other devices install and remove plugins on this one',
              ),
              value: controller.value.install,
              onChanged: enabled ? controller.setInstall : null,
            ),
            const Divider(),
            SwitchListTile(
              key: const ValueKey('remote-invoke-switch'),
              secondary: const Icon(Icons.settings_remote_outlined),
              title: const Text('Allow remote plugin use'),
              subtitle: const Text(
                'Let your other devices, schedules and agents run plugins on this one',
              ),
              value: controller.value.invoke,
              onChanged: enabled ? controller.setInvoke : null,
            ),
            if (logStreaming != null) ...[
              const Divider(),
              ListenableBuilder(
                listenable: logStreaming!,
                builder: (context, _) => Column(
                  children: [
                    SwitchListTile(
                      key: const ValueKey('log-streaming-switch'),
                      secondary: const Icon(Icons.stream),
                      title: const Text('Allow log streaming'),
                      subtitle: const Text(
                        'Let you watch lines of files on this device live from your other devices. Lines leave this device (common secrets are masked first). Only folders you allowed in the Files plugin can be read.',
                      ),
                      value: logStreaming!.allowed,
                      onChanged: logStreaming!.saving
                          ? null
                          : logStreaming!.set,
                    ),
                    if (logStreaming!.error != null)
                      Padding(
                        padding: const EdgeInsets.fromLTRB(
                          PaiSpacing.lg,
                          0,
                          PaiSpacing.lg,
                          PaiSpacing.sm,
                        ),
                        child: Text(
                          logStreaming!.error!,
                          key: const ValueKey('log-streaming-error'),
                          style: TextStyle(
                            color: Theme.of(context).colorScheme.error,
                            fontSize: 12,
                          ),
                        ),
                      ),
                  ],
                ),
              ),
            ],
            if (resourceSharing != null) ...[
              const Divider(),
              ListenableBuilder(
                listenable: resourceSharing!,
                builder: (context, _) => Column(
                  children: [
                    SwitchListTile(
                      key: const ValueKey('resource-sharing-switch'),
                      secondary: const Icon(Icons.speed_outlined),
                      title: const Text('Share resource usage'),
                      subtitle: const Text(
                        'Share CPU, memory, battery and network figures of this device (no app or file names) with your PAI account, so it can later pick the best device for a task.',
                      ),
                      value: resourceSharing!.allowed,
                      onChanged: resourceSharing!.saving
                          ? null
                          : resourceSharing!.set,
                    ),
                    if (resourceSharing!.error != null)
                      Padding(
                        padding: const EdgeInsets.fromLTRB(
                          PaiSpacing.lg,
                          0,
                          PaiSpacing.lg,
                          PaiSpacing.sm,
                        ),
                        child: Text(
                          resourceSharing!.error!,
                          key: const ValueKey('resource-sharing-error'),
                          style: TextStyle(
                            color: Theme.of(context).colorScheme.error,
                            fontSize: 12,
                          ),
                        ),
                      ),
                  ],
                ),
              ),
            ],
            if (controller.error != null)
              Padding(
                padding: const EdgeInsets.fromLTRB(
                  PaiSpacing.lg,
                  PaiSpacing.xs,
                  PaiSpacing.lg,
                  PaiSpacing.sm,
                ),
                child: Text(
                  controller.error!,
                  key: const ValueKey('remote-access-error'),
                  style: TextStyle(
                    color: Theme.of(context).colorScheme.error,
                    fontSize: 12,
                  ),
                ),
              ),
          ],
        );
      },
    );
  }
}
