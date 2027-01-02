part of 'profile_screen.dart';

// The quiet look's Settings (boards Settings and PhoneSettings, PAI-FE-011). Desktop: the account and the
// sections in a list at the left, the open section at the right. Phone: one grouped list; a section opens as its
// own page. Every section is the form or switch the HUD screen uses, so loading, saving and signing out behave the
// same.

enum _QuietSection {
  about('About you', 'What PAI knows about you, used to word replies. Only you can see it.', PaiGlyphs.agents),
  personalization(
    'Personalization',
    'How PAI talks to you and what you like. Used only to word its replies.',
    PaiGlyphs.note,
  ),
  wakeWord(
    'Wake word',
    'Start talking to PAI without touching the screen. Pick one of the words PAI knows, or ask for your own.',
    PaiGlyphs.mic,
    phoneSubtitle: 'Start talking to PAI without touching the screen.',
  ),
  speech(
    'Speech',
    'Where PAI listens and speaks: on your PAI server or on this device. And which voice it has.',
    PaiGlyphs.waveform,
    phoneSubtitle: 'Where your voice is turned into text.',
  ),
  server(
    'PAI server',
    'The address of the PAI server this app talks to. Use the computer’s IP (like 192.168.1.20) or a host name; the '
        'port defaults to ${ServerAddress.defaultPort}.',
    PaiGlyphs.server,
    phoneSubtitle: 'The server this app talks to.',
  ),
  cloud(
    'Cloud server',
    'Run heavy tasks on a server PAI keeps for you, so they do not depend on this phone or laptop. You can have one. '
        'It stops by itself when idle and keeps its files.',
    PaiGlyphs.cloud,
    phoneSubtitle: 'Stops by itself when idle and keeps its files.',
  ),
  devices(
    'Devices and remote access',
    'What your other devices may do on this one, and every device on your account.',
    PaiGlyphs.laptop,
  ),
  suggestions('Suggestions', 'What PAI may bring up by itself.', PaiGlyphs.info),
  learned('What PAI has learned', 'Notes from requests that went wrong and then worked.', PaiGlyphs.note),
  usage('Usage', 'What your requests to the models cost this month. Starts again on the 1st.', PaiGlyphs.chart),
  appearance('Appearance', 'How this app looks, and what it does in the background.', PaiGlyphs.eye),
  password(
    'Password',
    'Change the password you sign in with. This device stays signed in; every other session signs out.',
    PaiGlyphs.lock,
    phoneSubtitle: '',
  ),
  twoFactor(
    'Two-step verification',
    'After your password, signing in also asks for a code from an authenticator app on your phone.',
    PaiGlyphs.shield,
    phoneSubtitle: '',
  );

  const _QuietSection(this.title, this.subtitle, this.glyph, {this.phoneSubtitle});
  final String title;
  final String subtitle;
  final PaiGlyph glyph;

  /// The shorter line under the title on a phone page; empty = none; null = [subtitle].
  final String? phoneSubtitle;

  Color get color => switch (this) {
    about => PaiTileColors.purple,
    personalization => PaiTileColors.pink,
    wakeWord => PaiTileColors.teal,
    speech => PaiTileColors.blue,
    server => PaiTileColors.blue,
    cloud => PaiTileColors.cyan,
    devices => PaiTileColors.green,
    suggestions => PaiTileColors.amber,
    learned => PaiTileColors.teal,
    usage => const Color(0xFFEA580C),
    appearance || password => const Color(0xFF52525B),
    twoFactor => PaiTileColors.teal,
  };
}

extension _QuietProfile on _ProfileScreenState {
  List<List<_QuietSection>> get _quietGroups => [
    [
      if (widget.account != null) ...[_QuietSection.about, _QuietSection.personalization],
      _QuietSection.wakeWord,
      _QuietSection.speech,
    ],
    [
      if (widget.serverSection != null) _QuietSection.server,
      if (widget.cloudServer != null) _QuietSection.cloud,
      _QuietSection.devices,
      if (widget.account != null) ...[_QuietSection.suggestions, _QuietSection.learned, _QuietSection.usage],
    ],
    [
      _QuietSection.appearance,
      if (widget.account != null) ...[_QuietSection.password, _QuietSection.twoFactor],
    ],
  ];

  _QuietSection get _quietSelected =>
      _quietSection ?? (widget.account != null ? _QuietSection.about : _QuietSection.wakeWord);

  Future<void> _quietSignOut() async {
    if (await confirmQuietSignOut(context)) await widget.onLogout();
  }

  Widget _quietBuild(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    final Widget body;
    if (_loading && _profile == null) {
      body = const Center(child: CircularProgressIndicator(strokeWidth: 2));
    } else if (_error != null && _profile == null) {
      body = ListView(
        padding: const EdgeInsets.fromLTRB(20, 24, 20, 32),
        children: [
          Center(
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 560),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  _pProblem(context, 'Could not load your settings. $_error', _load),
                  if (widget.serverSection != null) ...[
                    const SizedBox(height: 20),
                    _pLabel(context, 'PAI server'),
                    widget.serverSection!,
                  ],
                ],
              ),
            ),
          ),
        ],
      );
    } else {
      body = phone ? _quietPhoneList(context) : _quietDesktop(context);
    }
    return Scaffold(
      backgroundColor: phone ? d.grouped : d.base,
      body: SafeArea(
        bottom: false,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            if (!phone)
              Container(
                height: 52,
                padding: const EdgeInsets.only(left: 28, right: 16),
                decoration: BoxDecoration(
                  border: Border(bottom: BorderSide(color: d.hairline)),
                ),
                child: Row(
                  children: [
                    Expanded(
                      child: Text(
                        'Settings',
                        style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: context.pai.strong),
                      ),
                    ),
                    PaiIconButton(
                      key: const Key('settings-refresh'),
                      glyph: PaiGlyphs.refresh,
                      tooltip: 'Refresh',
                      onPressed: _loading ? null : _load,
                    ),
                  ],
                ),
              ),
            Expanded(child: body),
          ],
        ),
      ),
    );
  }

  // ------------------------------------------------------------------ desktop

  Widget _quietDesktop(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final section = _quietSelected;
    final email = _profile?.email ?? '';
    Widget item(_QuietSection s) {
      final selected = s == section;
      return Padding(
        padding: const EdgeInsets.symmetric(vertical: 1),
        child: Material(
          color: selected ? d.selection : Colors.transparent,
          borderRadius: BorderRadius.circular(8),
          child: InkWell(
            key: Key('settings-nav-${s.name}'),
            borderRadius: BorderRadius.circular(8),
            onTap: () => _set(() => _quietSection = s),
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 6),
              child: Row(
                children: [
                  PaiTile(s.glyph, color: s.color, size: 22),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Text(
                      s.title,
                      style: TextStyle(
                        fontSize: 14,
                        fontWeight: selected ? FontWeight.w600 : FontWeight.w500,
                        color: p.strong,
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

    final nav = Container(
      width: 250,
      decoration: BoxDecoration(
        border: Border(right: BorderSide(color: d.hairline)),
      ),
      child: ListView(
        key: const Key('settings-nav'),
        padding: const EdgeInsets.fromLTRB(12, 18, 12, 18),
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(10, 6, 8, 18),
            child: Row(
              children: [
                PaiAvatar(_profile?.initials ?? '?', size: 44),
                const SizedBox(width: 12),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        email.isEmpty ? 'Your account' : email,
                        key: const Key('settings-account'),
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600, color: p.strong),
                      ),
                      Text(
                        'Signed in on ${_devices.length} ${_devices.length == 1 ? 'device' : 'devices'}',
                        style: TextStyle(fontSize: 12.5, color: p.muted),
                      ),
                    ],
                  ),
                ),
              ],
            ),
          ),
          for (final group in _quietGroups)
            if (group.isNotEmpty) ...[for (final s in group) item(s), const SizedBox(height: 14)],
          Material(
            color: Colors.transparent,
            borderRadius: BorderRadius.circular(8),
            child: InkWell(
              key: const Key('settings-sign-out'),
              borderRadius: BorderRadius.circular(8),
              onTap: _quietSignOut,
              child: Padding(
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 6),
                child: Row(
                  children: [
                    PaiTile(PaiGlyphs.back, color: const Color(0xFFB91C1C), size: 22),
                    const SizedBox(width: 10),
                    Text(
                      'Sign out',
                      style: TextStyle(fontSize: 14, fontWeight: FontWeight.w500, color: p.strong),
                    ),
                  ],
                ),
              ),
            ),
          ),
        ],
      ),
    );

    return Row(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        nav,
        Expanded(
          child: ListView(
            key: PageStorageKey('settings-section-${section.name}'),
            padding: const EdgeInsets.fromLTRB(32, 36, 32, 40),
            children: [
              Center(
                child: ConstrainedBox(
                  constraints: const BoxConstraints(maxWidth: 560),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      PaiLargeTitle(section.title, subtitle: _quietSubtitle(section)),
                      const SizedBox(height: 22),
                      ..._quietContent(context, section),
                    ],
                  ),
                ),
              ),
            ],
          ),
        ),
      ],
    );
  }

  String _quietSubtitle(_QuietSection s) {
    final server = widget.serverSection;
    if (s == _QuietSection.server && server is ServerSection) return '${s.subtitle} Now using ${server.currentUrl}.';
    return s.subtitle;
  }

  // ------------------------------------------------------------------ phone

  void _quietOpen(BuildContext context, _QuietSection s) => Navigator.of(context).push<void>(
    MaterialPageRoute<void>(
      builder: (_) => _QuietSettingsPage(section: s, tick: _quietTick, content: (context) => _quietContent(context, s)),
    ),
  );

  Widget _quietPhoneList(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final canPop = Navigator.of(context).canPop();
    final cloud = widget.cloudServer?.server;
    Widget value(String text) => Text(text, style: TextStyle(fontSize: 16, color: p.muted));
    PaiRow open(_QuietSection s, {String? trailing, String? subtitle}) => PaiRow(
      key: Key('settings-open-${s.name}'),
      title: s.title,
      subtitle: subtitle,
      trailing: trailing == null ? null : value(trailing),
      chevron: true,
      onTap: () => _quietOpen(context, s),
    );

    return ListView(
      key: const Key('settings-list'),
      padding: const EdgeInsets.fromLTRB(20, 0, 20, 32),
      children: [
        if (canPop)
          Align(alignment: Alignment.centerLeft, child: _quietBack(context, 'Back'))
        else
          const SizedBox(height: 12),
        const PaiLargeTitle('Settings'),
        const SizedBox(height: 16),
        if (widget.account != null) ...[
          _pLabel(context, 'About you'),
          PaiGroup(
            dividerIndent: 14,
            children: [
              open(_QuietSection.about, trailing: _profile?.email),
              open(_QuietSection.personalization, trailing: 'Tone, interests'),
            ],
          ),
          const SizedBox(height: 20),
        ],
        _pLabel(context, 'Voice'),
        PaiGroup(
          dividerIndent: 14,
          children: [
            open(_QuietSection.wakeWord, subtitle: 'Start talking to PAI hands-free'),
            open(_QuietSection.speech, subtitle: 'On the server or on this device'),
          ],
        ),
        const SizedBox(height: 20),
        _pLabel(context, 'Server'),
        PaiGroup(
          dividerIndent: 14,
          children: [
            if (widget.serverSection != null) open(_QuietSection.server),
            if (widget.cloudServer != null)
              open(
                _QuietSection.cloud,
                trailing: cloud == null ? 'Not set up' : cloud.status[0].toUpperCase() + cloud.status.substring(1),
              ),
            open(_QuietSection.devices, trailing: '${_devices.length}'),
            if (widget.account != null) open(_QuietSection.suggestions),
            if (widget.account != null) open(_QuietSection.learned),
            if (widget.account != null)
              UsageSummaryRow(service: widget.account!, onTap: () => _quietOpen(context, _QuietSection.usage)),
          ],
        ),
        const SizedBox(height: 20),
        _pLabel(context, 'Appearance'),
        _quietThemeSegments(context, expand: true),
        const SizedBox(height: 20),
        _pLabel(context, 'This app'),
        _quietAppGroup(context),
        if (widget.account != null) ...[
          const SizedBox(height: 20),
          _pLabel(context, 'Security'),
          PaiGroup(dividerIndent: 14, children: [open(_QuietSection.password), open(_QuietSection.twoFactor)]),
        ],
        const SizedBox(height: 24),
        Material(
          color: d.raised,
          borderRadius: BorderRadius.circular(12),
          child: InkWell(
            key: const Key('settings-sign-out'),
            borderRadius: BorderRadius.circular(12),
            onTap: _quietSignOut,
            child: Container(
              height: 48,
              alignment: Alignment.center,
              decoration: BoxDecoration(
                borderRadius: BorderRadius.circular(12),
                border: Border.all(color: d.hairline),
              ),
              child: Text(
                'Sign out',
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.w500, color: p.red),
              ),
            ),
          ),
        ),
      ],
    );
  }

  // ------------------------------------------------------------------ sections

  List<Widget> _quietContent(BuildContext context, _QuietSection s) {
    final thisDevice = _thisDevice;
    switch (s) {
      case _QuietSection.about:
        return [
          AboutYouSection(service: widget.account!),
          if (thisDevice != null) ...[
            const SizedBox(height: 24),
            DeviceNameSection(
              key: ValueKey('device-name-${thisDevice.id}'),
              service: widget.account!,
              deviceId: thisDevice.id,
              initialName: thisDevice.name,
              onRenamed: _onDeviceRenamed,
            ),
          ],
        ];
      case _QuietSection.personalization:
        return [PersonalizationSection(service: widget.account!)];
      case _QuietSection.wakeWord:
        return [
          WakeWordSection(
            service: WakeWordService(widget.service.api),
            listeningSupported: OpenWakeWordDetector.platformSupported,
          ),
        ];
      case _QuietSection.speech:
        return [SpeechSettings(api: widget.service.api)];
      case _QuietSection.server:
        return [widget.serverSection!];
      case _QuietSection.cloud:
        return [CloudServerSection(controller: widget.cloudServer!)];
      case _QuietSection.devices:
        return [
          if (widget.remoteAccess != null) ...[
            _pLabel(context, 'This device'),
            _quietRemoteAccess(context),
            const SizedBox(height: 24),
          ],
          _pLabel(context, 'Your devices'),
          _quietDeviceList(context),
        ];
      case _QuietSection.password:
        return [PasswordSection(service: widget.account!)];
      case _QuietSection.twoFactor:
        return [TwoFactorSection(service: TwoFactorService(widget.account!.api))];
      case _QuietSection.suggestions:
        return [SuggestionSettings(api: SuggestionApi(widget.account!.api))];
      case _QuietSection.learned:
        return [LearnedSection(api: LearnedApi(widget.account!.api))];
      case _QuietSection.usage:
        return [UsageSection(service: widget.account!)];
      case _QuietSection.appearance:
        return [
          _pLabel(context, 'Theme'),
          _quietThemeSegments(context, expand: paiIsPhone(context)),
          const SizedBox(height: 24),
          _pLabel(context, 'This app'),
          _quietAppGroup(context),
        ];
    }
  }

  Widget _quietThemeSegments(BuildContext context, {required bool expand}) => Align(
    alignment: Alignment.centerLeft,
    child: PaiSegments<bool>(
      key: const Key('settings-theme'),
      expand: expand,
      items: const [(false, 'Light', Key('settings-theme-light')), (true, 'Dark', Key('settings-theme-dark'))],
      value: widget.settings.darkModeEnabled,
      onChanged: widget.settings.setDarkModeEnabled,
    ),
  );

  Widget _quietAppGroup(BuildContext context) {
    final s = widget.settings;
    PaiRow toggle(String key, String title, String subtitle, bool value, ValueChanged<bool> onChanged) => PaiRow(
      title: title,
      subtitle: subtitle,
      trailing: PaiSwitch(key: Key(key), value: value, onChanged: onChanged, label: title),
    );
    return PaiGroup(
      dividerIndent: 14,
      children: [
        toggle(
          'settings-notifications',
          'Notifications',
          'Push alerts for task events',
          s.notificationsEnabled,
          s.setNotificationsEnabled,
        ),
        toggle(
          'settings-auto-sync',
          'Auto-sync',
          'Keep plugins and sessions in sync',
          s.autoSyncEnabled,
          s.setAutoSyncEnabled,
        ),
        toggle(
          'settings-location',
          'Background location',
          'Allow location-aware capabilities',
          s.backgroundLocationEnabled,
          s.setBackgroundLocationEnabled,
        ),
        PaiRow(
          key: const Key('open-help'),
          title: 'Help',
          subtitle: 'What you can ask PAI',
          chevron: true,
          onTap: () => HelpScreen.open(context),
        ),
        if (UpdateService.supported)
          PaiRow(
            title: 'App updates',
            subtitle: 'Check for a new PAI version',
            chevron: true,
            onTap: () => openUpdatesScreen(context, widget.service.api),
          ),
      ],
    );
  }

  Widget _quietRemoteAccess(BuildContext context) {
    final p = context.pai;
    final remote = widget.remoteAccess!;
    final logs = widget.logStreaming;
    final sharing = widget.resourceSharing;
    return ListenableBuilder(
      listenable: Listenable.merge([remote, ?logs, ?sharing]),
      builder: (context, _) {
        PaiRow toggle(String key, String title, String subtitle, bool value, ValueChanged<bool>? onChanged) => PaiRow(
          title: title,
          subtitle: subtitle,
          trailing: PaiSwitch(key: ValueKey(key), value: value, onChanged: onChanged, label: title),
        );
        final errors = [remote.error, logs?.error, sharing?.error].whereType<String>().toList();
        return Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            PaiGroup(
              dividerIndent: 14,
              children: [
                toggle(
                  'remote-install-switch',
                  'Allow remote plugin install',
                  'Let your other devices install and remove plugins on this one',
                  remote.value.install,
                  remote.saving ? null : remote.setInstall,
                ),
                toggle(
                  'remote-invoke-switch',
                  'Allow remote plugin use',
                  'Let your other devices, schedules and agents run plugins on this one',
                  remote.value.invoke,
                  remote.saving ? null : remote.setInvoke,
                ),
                if (logs != null)
                  toggle(
                    'log-streaming-switch',
                    'Allow log streaming',
                    'Watch files on this device live from your other devices; secrets are masked first. Only folders '
                        'allowed in the Files plugin.',
                    logs.allowed,
                    logs.saving ? null : logs.set,
                  ),
                if (sharing != null)
                  toggle(
                    'resource-sharing-switch',
                    'Share resource usage',
                    'CPU, memory, battery and network figures (no app or file names), so PAI can pick a device.',
                    sharing.allowed,
                    sharing.saving ? null : sharing.set,
                  ),
              ],
            ),
            for (final e in errors)
              Padding(
                padding: const EdgeInsets.fromLTRB(4, 8, 4, 0),
                child: Text(
                  e,
                  key: const ValueKey('remote-access-error'),
                  style: TextStyle(fontSize: 12.5, color: p.red),
                ),
              ),
          ],
        );
      },
    );
  }

  Widget _quietDeviceList(BuildContext context) {
    final p = context.pai;
    if (_devices.isEmpty) {
      return Text('No devices registered to this account.', style: TextStyle(fontSize: 13.5, color: p.muted));
    }
    final cloudId = widget.cloudServer?.server?.deviceId;
    PaiGlyph glyph(DeviceInfo d) {
      final kind = '${d.deviceType} ${d.platform}'.toLowerCase();
      if (kind.contains('server')) return PaiGlyphs.server;
      if (kind.contains('phone') || kind.contains('android') || kind.contains('ios')) return PaiGlyphs.phone;
      return PaiGlyphs.laptop;
    }

    return PaiGroup(
      children: [
        for (final dev in _devices)
          PaiRow(
            key: Key('settings-device-${dev.id}'),
            leading: PaiTile(glyph(dev), color: dev.connected ? PaiTileColors.green : PaiTileColors.grey),
            title: dev.name,
            subtitle: dev.isCurrent
                ? 'This device'
                : dev.connected
                ? 'Online'
                : dev.lastSeenLabel,
            subtitleColor: dev.connected ? p.green : null,
            trailing: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                if (!dev.isCurrent && dev.connected)
                  TextButton(
                    key: Key('device-disconnect-${dev.id}'),
                    onPressed: () => _confirm(
                      title: 'Disconnect device?',
                      message:
                          '"${dev.name}" will be signed out of the live connection. It stays registered and can '
                          'reconnect later.',
                      confirmLabel: 'Disconnect',
                      action: () => widget.service.disconnectDevice(dev.id),
                    ),
                    child: Text('Disconnect', style: TextStyle(fontSize: 13, color: context.design.accentText)),
                  ),
                if (!dev.isCurrent && dev.id != cloudId)
                  TextButton(
                    key: Key('device-remove-${dev.id}'),
                    onPressed: () => _confirm(
                      title: 'Remove device?',
                      message:
                          '"${dev.name}" will be permanently unregistered from this account. If the app still runs '
                          'on it, it registers again under a new id on its next start.',
                      confirmLabel: 'Remove',
                      destructive: true,
                      action: () async {
                        await widget.service.removeDevice(dev.id);
                        await widget.settings.forgetDevice(dev.id);
                      },
                    ),
                    child: Text('Remove', style: TextStyle(fontSize: 13, color: p.red)),
                  ),
              ],
            ),
          ),
      ],
    );
  }
}

Widget _quietBack(BuildContext context, String label) {
  final d = context.design;
  return Semantics(
    button: true,
    label: label,
    excludeSemantics: true,
    child: InkWell(
      key: const Key('settings-back'),
      borderRadius: BorderRadius.circular(8),
      onTap: () => Navigator.of(context).maybePop(),
      child: SizedBox(
        height: 44,
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            PaiIcon(PaiGlyphs.chevronLeft, size: 22, color: d.accentText, strokeWidth: 2.2),
            const SizedBox(width: 2),
            Text(
              label,
              style: TextStyle(fontSize: 16, fontWeight: FontWeight.w500, color: d.accentText),
            ),
          ],
        ),
      ),
    ),
  );
}

/// One section as its own page on a phone; it rebuilds whenever the Settings screen changes ([tick]).
class _QuietSettingsPage extends StatelessWidget {
  const _QuietSettingsPage({required this.section, required this.tick, required this.content});
  final _QuietSection section;
  final ValueNotifier<int> tick;
  final List<Widget> Function(BuildContext context) content;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    return Scaffold(
      backgroundColor: d.grouped,
      body: SafeArea(
        bottom: false,
        child: ValueListenableBuilder<int>(
          valueListenable: tick,
          builder: (context, _, _) => ListView(
            key: Key('settings-page-${section.name}'),
            padding: const EdgeInsets.fromLTRB(20, 0, 20, 32),
            children: [
              Align(alignment: Alignment.centerLeft, child: _quietBack(context, 'Settings')),
              PaiLargeTitle(
                section.title,
                subtitle: switch (section.phoneSubtitle) {
                  null => section.subtitle,
                  '' => null,
                  final String short => short,
                },
              ),
              const SizedBox(height: 20),
              ...content(context),
            ],
          ),
        ),
      ),
    );
  }
}

Widget _pLabel(BuildContext context, String text) => Padding(
  padding: const EdgeInsets.fromLTRB(4, 0, 4, 8),
  child: Text(
    text,
    style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: context.pai.muted),
  ),
);

Widget _pProblem(BuildContext context, String message, VoidCallback onRetry) => Container(
  key: const Key('settings-error'),
  padding: const EdgeInsets.fromLTRB(14, 6, 6, 6),
  decoration: BoxDecoration(
    color: context.design.raised,
    borderRadius: BorderRadius.circular(12),
    border: Border.all(color: context.design.hairline),
  ),
  child: Row(
    children: [
      Expanded(
        child: Text(message, style: TextStyle(fontSize: 13, color: context.pai.red)),
      ),
      TextButton(onPressed: onRetry, child: const Text('Retry')),
    ],
  ),
);
