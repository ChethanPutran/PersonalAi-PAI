/// "App updates" screen: channel, check now, current/available version, release notes, progress, install, toggles.
library;

import 'package:flutter/material.dart';

import '../core/api/api_client.dart';
import 'update_policy.dart';
import 'update_service.dart';
import 'update_version.dart';

/// Opens the screen from a settings entry. [api] is the app's authenticated client (used for the backend relay).
Future<void> openUpdatesScreen(BuildContext context, ApiClient? api) {
  final service = UpdateService.instance..start(api: api);
  return Navigator.of(context).push<void>(
    MaterialPageRoute<void>(builder: (_) => UpdatesScreen(service: service)),
  );
}

class UpdatesScreen extends StatefulWidget {
  const UpdatesScreen({super.key, required this.service});

  final UpdateService service;

  @override
  State<UpdatesScreen> createState() => _UpdatesScreenState();
}

class _UpdatesScreenState extends State<UpdatesScreen> {
  @override
  void initState() {
    super.initState();
    widget.service.loadSettings();
  }

  static String _channelLabel(ReleaseChannel c) {
    switch (c) {
      case ReleaseChannel.stable:
        return 'Stable';
      case ReleaseChannel.beta:
        return 'Beta (also stable)';
      case ReleaseChannel.dev:
        return 'Dev (everything)';
    }
  }

  static String _when(DateTime? t) {
    if (t == null) return 'never';
    final d = DateTime.now().difference(t);
    if (d.inMinutes < 1) return 'just now';
    if (d.inHours < 1) return '${d.inMinutes} min ago';
    if (d.inDays < 1) return '${d.inHours} h ago';
    return '${d.inDays} d ago';
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: const Text('App updates')),
      body: ListenableBuilder(
        listenable: widget.service,
        builder: (context, _) => _body(context),
      ),
    );
  }

  Widget _body(BuildContext context) {
    final s = widget.service;
    final theme = Theme.of(context);
    if (!UpdateService.supported) {
      return const Padding(
        padding: EdgeInsets.all(16),
        child: Text('In-app updates are only available on Android.'),
      );
    }
    final c = s.candidate;
    final working = s.phase == UpdatePhase.checking ||
        s.phase == UpdatePhase.downloading ||
        s.phase == UpdatePhase.installing;

    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        if (!s.hasTrustedKey)
          Card(
            color: theme.colorScheme.errorContainer,
            child: const Padding(
              padding: EdgeInsets.all(12),
              child: Text(
                'This build has no update signing key, so every update is refused. '
                'Nothing can be installed from here until a key is added to the app.',
              ),
            ),
          ),
        ListTile(
          contentPadding: EdgeInsets.zero,
          title: const Text('Installed version'),
          subtitle: Text('${s.installedVersion} (build ${s.installedVersionCode})'),
        ),
        ListTile(
          contentPadding: EdgeInsets.zero,
          title: const Text('Update channel'),
          trailing: DropdownButton<ReleaseChannel>(
            value: s.channel,
            items: [
              for (final ch in ReleaseChannel.values)
                DropdownMenuItem<ReleaseChannel>(value: ch, child: Text(_channelLabel(ch))),
            ],
            onChanged: working
                ? null
                : (v) {
                    if (v != null) s.setChannel(v);
                  },
          ),
        ),
        const SizedBox(height: 8),
        Row(
          children: [
            FilledButton.icon(
              onPressed: working ? null : () => s.checkNow(),
              icon: const Icon(Icons.refresh),
              label: const Text('Check now'),
            ),
            const SizedBox(width: 12),
            Expanded(child: Text('Last check: ${_when(s.lastCheck)}', style: theme.textTheme.bodySmall)),
          ],
        ),
        const SizedBox(height: 16),
        _statusCard(context, s, c),
        if (s.lastError != null)
          Padding(
            padding: const EdgeInsets.only(top: 12),
            child: Text(s.lastError!, style: TextStyle(color: theme.colorScheme.error)),
          ),
        if (s.note != null)
          Padding(padding: const EdgeInsets.only(top: 12), child: Text(s.note!)),
        if (c == null && s.skipped.isNotEmpty)
          Padding(
            padding: const EdgeInsets.only(top: 12),
            child: Text(s.skipped.first, style: theme.textTheme.bodySmall),
          ),
        const Divider(height: 32),
        SwitchListTile(
          contentPadding: EdgeInsets.zero,
          title: const Text('Check automatically'),
          subtitle: const Text('At start, when you return to the app, and every few hours while it is open'),
          value: s.autoCheck,
          onChanged: s.setAutoCheck,
        ),
        SwitchListTile(
          contentPadding: EdgeInsets.zero,
          title: const Text('Download on Wi-Fi only'),
          subtitle: const Text('Automatic downloads wait for an unmetered network'),
          value: s.wifiOnly,
          onChanged: s.setWifiOnly,
        ),
        SwitchListTile(
          contentPadding: EdgeInsets.zero,
          title: const Text('Install when idle'),
          subtitle: const Text('Start the install when the app goes to the background. Android may still ask you to confirm.'),
          value: s.autoInstall,
          onChanged: s.setAutoInstall,
        ),
      ],
    );
  }

  Widget _statusCard(BuildContext context, UpdateService s, UpdateCandidate? c) {
    final theme = Theme.of(context);
    if (s.phase == UpdatePhase.checking) {
      return const ListTile(
        contentPadding: EdgeInsets.zero,
        leading: SizedBox(width: 24, height: 24, child: CircularProgressIndicator(strokeWidth: 2)),
        title: Text('Checking for updates'),
      );
    }
    if (c == null) {
      if (s.phase == UpdatePhase.upToDate) {
        return const ListTile(
          contentPadding: EdgeInsets.zero,
          leading: Icon(Icons.check_circle_outline),
          title: Text('You are up to date'),
        );
      }
      return const SizedBox.shrink();
    }
    final log = c.release.changelog;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text('Update available: ${c.version}', style: theme.textTheme.titleMedium),
            Text('${c.release.channel.wire} channel, ${(c.artifact.size / (1024 * 1024)).toStringAsFixed(1)} MB',
                style: theme.textTheme.bodySmall),
            if (!log.isEmpty) ...[
              const SizedBox(height: 8),
              if (log.summary.isNotEmpty) Text(log.summary),
              for (final t in log.breaking) Text('Breaking: $t', style: TextStyle(color: theme.colorScheme.error)),
              for (final t in log.features) Text('+ $t'),
              for (final t in log.fixes) Text('Fix: $t'),
            ],
            if (s.phase == UpdatePhase.downloading) ...[
              const SizedBox(height: 12),
              LinearProgressIndicator(value: s.progress),
              Text('${(s.progress * 100).round()}%', style: theme.textTheme.bodySmall),
            ],
            const SizedBox(height: 12),
            Wrap(
              spacing: 8,
              children: [
                if (s.phase == UpdatePhase.available || s.phase == UpdatePhase.error && s.readyFile == null)
                  FilledButton(
                    onPressed: s.busy ? null : () => s.download(userInitiated: true),
                    child: const Text('Download'),
                  ),
                if (s.phase == UpdatePhase.ready || s.phase == UpdatePhase.error && s.readyFile != null)
                  FilledButton(
                    onPressed: s.busy ? null : () => s.installNow(),
                    child: const Text('Install now'),
                  ),
                if (s.phase == UpdatePhase.awaitingUser)
                  FilledButton(
                    onPressed: s.confirmPendingInstall,
                    child: const Text('Show confirmation'),
                  ),
                if (!s.canInstall && (s.phase == UpdatePhase.ready || s.phase == UpdatePhase.awaitingUser))
                  OutlinedButton(
                    onPressed: () => s.installer.openInstallSettings(),
                    child: const Text('Allow installs'),
                  ),
              ],
            ),
          ],
        ),
      ),
    );
  }
}
