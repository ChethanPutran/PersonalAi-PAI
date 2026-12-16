import 'dart:async';

import 'package:flutter/material.dart';

import '../../agents/agent_service.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';
import 'agents_screen.dart' show quietAgentPill, quietAgentState, quietAgentTile, stateStyle;

part 'agent_detail_quiet.dart';

/// One agent: its state, a live feed of what it thinks / does / sees / says, and the controls
/// (pause, resume, stop, and a box to talk to it or answer its question).
class AgentDetailScreen extends StatefulWidget {
  const AgentDetailScreen({
    super.key,
    required this.service,
    required this.initial,
    this.pollEvery = const Duration(seconds: 2),
    this.embedded = false,
    this.onChanged,
  });

  final AgentService service;
  final AgentRunInfo initial;
  final Duration pollEvery;

  /// Quiet look: drawn as the pane beside the agents list (no back link, no page background).
  final bool embedded;

  /// Called after a control or an answer changed the agent, so a list beside it can refresh.
  final VoidCallback? onChanged;

  @override
  State<AgentDetailScreen> createState() => _AgentDetailScreenState();
}

class _AgentDetailScreenState extends State<AgentDetailScreen> {
  late AgentRunInfo _agent = widget.initial;
  final List<AgentLogEvent> _events = [];
  int _cursor = 0;
  Timer? _timer;
  final _say = TextEditingController();
  final _scroll = ScrollController();
  String? _error;

  @override
  void initState() {
    super.initState();
    unawaited(_refresh());
    _timer = Timer.periodic(widget.pollEvery, (_) => _refresh());
  }

  @override
  void dispose() {
    _timer?.cancel();
    _say.dispose();
    _scroll.dispose();
    super.dispose();
  }

  Future<void> _refresh() async {
    try {
      final a = await widget.service.get(widget.initial.id);
      final l = await widget.service.log(widget.initial.id, after: _cursor);
      if (!mounted) return;
      setState(() {
        _agent = a;
        _events.addAll(l.events.where((e) => e.summary != null && e.kind != 'state'));
        _cursor = l.lastSeq;
        _error = null;
      });
      if (l.events.isNotEmpty) _toEnd();
      if (!a.state.isActive) _timer?.cancel(); // finished: one last read was enough
    } catch (_) {
      if (mounted) setState(() => _error = 'Could not reach the server.');
    }
  }

  void _toEnd() => WidgetsBinding.instance.addPostFrameCallback((_) {
    if (_scroll.hasClients) _scroll.jumpTo(_scroll.position.maxScrollExtent);
  });

  Future<void> _do(Future<void> Function(String) op) async {
    try {
      await op(_agent.id);
    } catch (_) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('That did not work.')));
    }
    _timer ??= Timer.periodic(widget.pollEvery, (_) => _refresh());
    await _refresh();
    widget.onChanged?.call();
  }

  Future<void> _send() async {
    final t = _say.text.trim();
    if (t.isEmpty) return;
    _say.clear();
    await _do((id) => widget.service.message(id, t));
  }

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _quietBuild(context);
    final s = stateStyle(context, _agent);
    final text = Theme.of(context).textTheme;
    final paused = _agent.state == AgentRunState.paused;
    final active = _agent.state.isActive;
    return HudScaffold(
      appBar: HudAppBar(
        titleWidget: Text(s.label.toUpperCase(), style: text.titleMedium?.copyWith(letterSpacing: 2, color: s.color)),
        actions: [
          if (active && !paused)
            HudIconButton(tooltip: 'Pause', icon: Icons.pause, onPressed: () => _do(widget.service.pause)),
          if (paused)
            HudIconButton(
              tooltip: 'Resume',
              icon: Icons.play_arrow,
              active: true,
              onPressed: () => _do(widget.service.resume),
            ),
          if (active)
            HudIconButton(
              tooltip: 'Stop',
              icon: Icons.stop,
              color: Theme.of(context).colorScheme.error,
              onPressed: () => _do(widget.service.cancel),
            ),
        ],
      ),
      body: Column(
        children: [
          Padding(
            padding: const EdgeInsets.all(PaiSpacing.md),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(_agent.goal.isEmpty ? _agent.name : _agent.goal, style: text.titleSmall),
                const SizedBox(height: PaiSpacing.xs),
                Text('${_agent.steps} steps', style: text.bodySmall?.copyWith(color: context.pai.muted)),
                if (_agent.tools.isNotEmpty)
                  Padding(
                    padding: const EdgeInsets.only(top: PaiSpacing.xs),
                    child: Wrap(
                      spacing: 4,
                      runSpacing: 2,
                      children: [
                        for (final t in _agent.tools.take(12))
                          Chip(
                            label: Text(t, style: const TextStyle(fontSize: 11)),
                            visualDensity: VisualDensity.compact,
                          ),
                        if (_agent.tools.length > 12)
                          Chip(label: Text('+${_agent.tools.length - 12}'), visualDensity: VisualDensity.compact),
                      ],
                    ),
                  ),
                if (_error != null) Text(_error!, style: TextStyle(color: Theme.of(context).colorScheme.error)),
              ],
            ),
          ),
          const Divider(height: 1),
          Expanded(
            child: _events.isEmpty
                ? Center(
                    child: Text('Nothing yet', style: TextStyle(color: context.pai.muted)),
                  )
                : ListView.builder(
                    controller: _scroll,
                    padding: const EdgeInsets.all(PaiSpacing.md),
                    itemCount: _events.length,
                    itemBuilder: (_, i) => _EventTile(_events[i]),
                  ),
          ),
          if (_agent.pendingQuestion != null)
            Container(
              width: double.infinity,
              color: Colors.amber.withValues(alpha: 0.12),
              padding: const EdgeInsets.all(PaiSpacing.md),
              child: Text('The agent asks: ${_agent.pendingQuestion}', key: const Key('pending-question')),
            ),
          if (active)
            SafeArea(
              top: false,
              child: Padding(
                padding: const EdgeInsets.fromLTRB(PaiSpacing.md, PaiSpacing.sm, PaiSpacing.md, PaiSpacing.sm),
                child: Row(
                  children: [
                    Expanded(
                      child: TextField(
                        key: const Key('say-box'),
                        controller: _say,
                        decoration: InputDecoration(
                          hintText: _agent.pendingQuestion != null ? 'Your answer' : 'Tell the agent something',
                          border: const OutlineInputBorder(),
                          isDense: true,
                        ),
                        onSubmitted: (_) => _send(),
                      ),
                    ),
                    IconButton(
                      key: const Key('say-send'),
                      tooltip: 'Send',
                      onPressed: _send,
                      icon: const Icon(Icons.send),
                    ),
                  ],
                ),
              ),
            ),
        ],
      ),
    );
  }
}

class _EventTile extends StatelessWidget {
  const _EventTile(this.e);
  final AgentLogEvent e;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final (icon, color) = switch (e.kind) {
      'thought' => (Icons.psychology_outlined, context.pai.muted),
      'action' => (Icons.bolt, scheme.primary),
      'observation' => (
        e.data['ok'] == false ? Icons.error_outline : Icons.visibility_outlined,
        e.data['ok'] == false ? scheme.error : context.pai.muted,
      ),
      'message' => (Icons.chat_bubble_outline, scheme.secondary),
      'question' => (Icons.help_outline, Colors.amber),
      'user' => (Icons.person_outline, scheme.tertiary),
      'final' => (Icons.check_circle_outline, Colors.green),
      'error' => (Icons.error_outline, scheme.error),
      _ => (Icons.circle, context.pai.muted),
    };
    final s = e.summary ?? '';
    return Padding(
      padding: const EdgeInsets.only(bottom: PaiSpacing.sm),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(icon, size: 16, color: color),
          const SizedBox(width: PaiSpacing.sm),
          Expanded(
            child: Text(
              s.length > 600 ? '${s.substring(0, 600)}…' : s,
              style: e.kind == 'action' || e.kind == 'observation'
                  ? PaiText.mono(size: 12, color: color)
                  : Theme.of(context).textTheme.bodySmall,
            ),
          ),
        ],
      ),
    );
  }
}
