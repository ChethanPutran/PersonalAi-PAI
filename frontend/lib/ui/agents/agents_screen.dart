import 'dart:async';

import 'package:flutter/material.dart';

import '../../agents/agent_service.dart';
import '../../core/api/api_client.dart';
import '../../transfer/transfer_tracker.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';
import 'agent_detail_screen.dart';
import 'start_agent_sheet.dart';

part 'agents_quiet.dart';

/// The user's agents: start one with a goal, and pause / resume / stop any that are running.
class AgentsScreen extends StatefulWidget {
  const AgentsScreen({
    super.key,
    required this.service,
    this.deviceId,
    this.pollEvery = const Duration(seconds: 4),
    this.onOpenTransfers,
    this.onOpenLiveLog,
    this.onOpenTerminal,
    this.onOpenWatches,
    this.transfers,
    this.onOpenDocuments,
  });

  final AgentService service;

  /// This device: the agent's actions prefer it, and it is paused if this device goes offline.
  final String? deviceId;
  final Duration pollEvery;

  /// Opens the Transfers screen (files between the user's devices); null hides the button.
  final VoidCallback? onOpenTransfers;

  /// Opens the "Live log" dialog (watch a file on one of your devices). Null hides the button.
  final VoidCallback? onOpenLiveLog;

  /// Opens the "Terminal" dialog (a shell on one of your devices). Null hides the button.
  final VoidCallback? onOpenTerminal;

  /// Opens the Watches screen (jobs PAI is watching for you). Null hides the button.
  final VoidCallback? onOpenWatches;

  /// Live transfer progress, for the badge on the Transfers button.
  final TransferTracker? transfers;

  /// Opens the Documents screen (files uploaded to the backend for search); null hides the button.
  final VoidCallback? onOpenDocuments;

  @override
  State<AgentsScreen> createState() => _AgentsScreenState();
}

class _AgentsScreenState extends State<AgentsScreen> {
  List<AgentRunInfo> _agents = const [];
  bool _loaded = false;
  String? _error;
  Timer? _timer;

  // Quiet look: the agent shown beside the list (null = the first one), and the phone's answer box.
  String? _quietSelectedId;
  final _quietAnswer = TextEditingController();
  bool _quietSending = false;

  void _set(VoidCallback change) => setState(change);

  @override
  void initState() {
    super.initState();
    unawaited(_load());
    _timer = Timer.periodic(widget.pollEvery, (_) => _load());
  }

  @override
  void dispose() {
    _timer?.cancel();
    _quietAnswer.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    try {
      final list = await widget.service.list();
      if (!mounted) return;
      setState(() {
        _agents = list;
        _loaded = true;
        _error = null;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _loaded = true;
        _error = _plain(e);
      });
    }
  }

  static String _plain(Object e) =>
      e is ApiException ? 'The server said no (${e.statusCode}).' : 'Could not reach the server.';

  Future<void> _act(Future<void> Function(String) op, AgentRunInfo a) async {
    try {
      await op(a.id);
    } catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(_plain(e))));
    }
    await _load();
  }

  Future<void> _start() async {
    final started = await showStartAgentSheet(context, service: widget.service, deviceId: widget.deviceId);
    if (started == null || !mounted) return;
    await _load();
    if (!mounted) return;
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => AgentDetailScreen(service: widget.service, initial: started),
      ),
    );
    await _load();
  }

  Future<void> _open(AgentRunInfo a) async {
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => AgentDetailScreen(service: widget.service, initial: a),
      ),
    );
    await _load();
  }

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _quietBuild(context);
    final active = _agents.where((a) => a.state.isActive).toList();
    final done = _agents.where((a) => !a.state.isActive).toList();
    return HudScaffold(
      appBar: HudAppBar(
        title: 'Agents',
        actions: [
          if (widget.onOpenDocuments != null)
            HudIconButton(tooltip: 'Documents', icon: Icons.description_outlined, onPressed: widget.onOpenDocuments),
          if (widget.onOpenWatches != null)
            HudIconButton(
              key: const Key('open-watches'),
              tooltip: 'Watches',
              icon: Icons.visibility_outlined,
              onPressed: widget.onOpenWatches,
            ),
          if (widget.onOpenLiveLog != null)
            HudIconButton(
              key: const Key('open-live-log'),
              tooltip: 'Live log',
              icon: Icons.terminal,
              onPressed: widget.onOpenLiveLog,
            ),
          if (widget.onOpenTerminal != null)
            HudIconButton(
              key: const Key('open-terminal'),
              tooltip: 'Terminal',
              icon: Icons.dvr_outlined,
              onPressed: widget.onOpenTerminal,
            ),
          if (widget.onOpenTransfers != null)
            ListenableBuilder(
              listenable: widget.transfers ?? ValueNotifier<int>(0),
              builder: (_, _) {
                final n = widget.transfers?.activeCount ?? 0;
                return Badge(
                  isLabelVisible: n > 0,
                  label: Text('$n'),
                  child: HudIconButton(tooltip: 'Transfers', icon: Icons.swap_horiz, onPressed: widget.onOpenTransfers),
                );
              },
            ),
          HudIconButton(tooltip: 'Refresh', icon: Icons.refresh, onPressed: _load),
        ],
      ),
      floatingActionButton: FloatingActionButton.extended(
        key: const Key('new-agent'),
        onPressed: _start,
        icon: const Icon(Icons.smart_toy_outlined),
        label: const Text('New agent'),
      ),
      body: !_loaded
          ? const Center(child: CircularProgressIndicator())
          : RefreshIndicator(
              onRefresh: _load,
              child: ListView(
                padding: const EdgeInsets.fromLTRB(PaiSpacing.md, PaiSpacing.md, PaiSpacing.md, 96),
                children: [
                  if (_error != null)
                    Padding(
                      padding: const EdgeInsets.only(bottom: PaiSpacing.md),
                      child: Text(_error!, style: TextStyle(color: Theme.of(context).colorScheme.error)),
                    ),
                  if (_agents.isEmpty)
                    const _Empty()
                  else ...[
                    if (active.isNotEmpty) const _Header('Running'),
                    for (final a in active)
                      AgentCard(
                        agent: a,
                        onTap: () => _open(a),
                        onPause: () => _act(widget.service.pause, a),
                        onResume: () => _act(widget.service.resume, a),
                        onStop: () => _act(widget.service.cancel, a),
                      ),
                    if (done.isNotEmpty) const _Header('Finished'),
                    for (final a in done) AgentCard(agent: a, onTap: () => _open(a)),
                  ],
                ],
              ),
            ),
    );
  }
}

class _Header extends StatelessWidget {
  const _Header(this.text);
  final String text;
  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(top: PaiSpacing.md, bottom: PaiSpacing.sm),
    child: Text(
      text.toUpperCase(),
      style: Theme.of(context).textTheme.labelMedium?.copyWith(letterSpacing: 2, color: context.pai.muted),
    ),
  );
}

class _Empty extends StatelessWidget {
  const _Empty();
  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(top: 80),
    child: Column(
      children: [
        Icon(Icons.smart_toy_outlined, size: 48, color: context.pai.muted),
        const SizedBox(height: PaiSpacing.md),
        Text('No agents yet', style: Theme.of(context).textTheme.titleMedium),
        const SizedBox(height: PaiSpacing.xs),
        Text(
          'Give an agent a goal and it works on it step by step, even while you do something else.',
          textAlign: TextAlign.center,
          style: TextStyle(color: context.pai.muted),
        ),
      ],
    ),
  );
}

/// Label + colour for an agent state.
({String label, Color color}) stateStyle(BuildContext context, AgentRunInfo a) {
  final scheme = Theme.of(context).colorScheme;
  return switch (a.state) {
    AgentRunState.running || AgentRunState.pending => (label: 'Working', color: scheme.primary),
    AgentRunState.waitingUser => (label: 'Needs your answer', color: Colors.amber),
    AgentRunState.paused => (
      label: a.pauseReason == 'server_restart'
          ? 'Paused (server restarted)'
          : a.pausedByDeviceLoss
          ? 'Paused (device offline)'
          : 'Paused',
      color: Colors.orange,
    ),
    AgentRunState.completed => (label: 'Done', color: Colors.green),
    AgentRunState.failed => (label: 'Failed', color: scheme.error),
    AgentRunState.cancelled => (label: 'Stopped', color: scheme.outline),
    AgentRunState.unknown => (label: 'Unknown', color: scheme.outline),
  };
}

class AgentCard extends StatelessWidget {
  const AgentCard({super.key, required this.agent, required this.onTap, this.onPause, this.onResume, this.onStop});

  final AgentRunInfo agent;
  final VoidCallback onTap;
  final VoidCallback? onPause;
  final VoidCallback? onResume;
  final VoidCallback? onStop;

  @override
  Widget build(BuildContext context) {
    final s = stateStyle(context, agent);
    final text = Theme.of(context).textTheme;
    final paused = agent.state == AgentRunState.paused;
    return Card(
      margin: const EdgeInsets.only(bottom: PaiSpacing.sm),
      child: InkWell(
        onTap: onTap,
        child: Padding(
          padding: const EdgeInsets.all(PaiSpacing.md),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                agent.goal.isEmpty ? agent.name : agent.goal,
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
                style: text.titleSmall,
              ),
              const SizedBox(height: PaiSpacing.xs),
              Row(
                children: [
                  Icon(Icons.circle, size: 10, color: s.color),
                  const SizedBox(width: 6),
                  Flexible(
                    child: Text('${s.label} · ${agent.steps} steps', style: text.bodySmall?.copyWith(color: s.color)),
                  ),
                  const Spacer(),
                  if (agent.state.isActive && !paused && onPause != null)
                    HudIconButton(tooltip: 'Pause', icon: Icons.pause, onPressed: onPause),
                  if (paused && onResume != null)
                    HudIconButton(tooltip: 'Resume', icon: Icons.play_arrow, active: true, onPressed: onResume),
                  if (agent.state.isActive && onStop != null)
                    HudIconButton(
                      tooltip: 'Stop',
                      icon: Icons.stop,
                      color: Theme.of(context).colorScheme.error,
                      onPressed: onStop,
                    ),
                ],
              ),
              if (agent.pendingQuestion != null)
                Padding(
                  padding: const EdgeInsets.only(top: PaiSpacing.xs),
                  child: Text(
                    '“${agent.pendingQuestion}”',
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: text.bodySmall,
                  ),
                ),
            ],
          ),
        ),
      ),
    );
  }
}
