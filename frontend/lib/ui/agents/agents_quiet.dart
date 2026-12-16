part of 'agents_screen.dart';

// The quiet look's Agents (boards Agents and PhoneAgents, PAI-FE-011): the agents beside the selected one's live
// transcript on wide screens; on a phone the question an agent is waiting on at the top, then Working and Earlier,
// each row opening the agent's page. Start, pause, resume, stop and answers go through the same service calls as the
// HUD screen.

/// A state's words and colour in the quiet look.
(String, Color) quietAgentState(BuildContext context, AgentRunInfo a) {
  final p = context.pai;
  final d = context.design;
  return switch (a.state) {
    AgentRunState.running || AgentRunState.pending => ('Working', d.accentText),
    AgentRunState.waitingUser => ('Needs your answer', p.amber),
    AgentRunState.paused => (
      a.pauseReason == 'server_restart'
          ? 'Paused (server restarted)'
          : a.pausedByDeviceLoss
          ? 'Paused (device offline)'
          : 'Paused',
      p.amber,
    ),
    AgentRunState.completed => ('Done', p.green),
    AgentRunState.failed => ('Failed', p.red),
    AgentRunState.cancelled => ('Stopped', p.muted),
    AgentRunState.unknown => ('Unknown', p.muted),
  };
}

/// The agent's tile colour by state (the boards colour each row's tile).
Color quietAgentTile(AgentRunInfo a) => switch (a.state) {
  AgentRunState.waitingUser => PaiTileColors.purple,
  AgentRunState.running || AgentRunState.pending => PaiTileColors.blue,
  AgentRunState.paused => PaiTileColors.orange,
  AgentRunState.completed => PaiTileColors.green,
  AgentRunState.failed => PaiTileColors.grey,
  AgentRunState.cancelled => PaiTileColors.pink,
  AgentRunState.unknown => PaiTileColors.grey,
};

/// One line under the agent's name: what it is doing or how it ended.
String quietAgentLine(AgentRunInfo a) {
  String first(String? s) => (s ?? '').split('\n').first.trim();
  final steps = a.steps == 1 ? '1 step' : '${a.steps} steps';
  return switch (a.state) {
    AgentRunState.waitingUser => first(a.pendingQuestion).isEmpty ? 'Waiting for you' : first(a.pendingQuestion),
    AgentRunState.running || AgentRunState.pending => a.steps == 0 ? 'Starting' : 'Step ${a.steps}',
    AgentRunState.paused => 'Paused after $steps',
    AgentRunState.completed => first(a.result).isEmpty ? 'Done after $steps' : first(a.result),
    AgentRunState.failed => first(a.error).isEmpty ? 'Failed after $steps' : first(a.error),
    AgentRunState.cancelled => 'Stopped by you',
    AgentRunState.unknown => steps,
  };
}

Widget quietAgentPill(BuildContext context, String label, Color color) => Container(
  padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 3),
  decoration: BoxDecoration(color: color.withValues(alpha: 0.13), borderRadius: BorderRadius.circular(20)),
  child: Text(
    label,
    style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: color),
  ),
);

const _agentsNote =
    'Agents are a plugin you switch on in Capabilities. They use only your own capabilities and ask before anything '
    'risky, like any request.';

extension _QuietAgents on _AgentsScreenState {
  AgentRunInfo? get _quietSelected {
    if (_agents.isEmpty) return null;
    return _agents.where((a) => a.id == _quietSelectedId).firstOrNull ?? _agents.first;
  }

  Future<void> _quietStart() async {
    final started = await showStartAgentSheet(context, service: widget.service, deviceId: widget.deviceId);
    if (started == null || !mounted) return;
    _set(() => _quietSelectedId = started.id);
    await _load();
    if (!mounted || !paiIsPhone(context)) return;
    await _open(started);
  }

  Future<void> _quietAnswerSend(AgentRunInfo a) async {
    final t = _quietAnswer.text.trim();
    if (t.isEmpty || _quietSending) return;
    _set(() => _quietSending = true);
    try {
      await widget.service.message(a.id, t);
      _quietAnswer.clear();
    } catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(_AgentsScreenState._plain(e))));
    } finally {
      if (mounted) _set(() => _quietSending = false);
    }
    await _load();
  }

  Widget _quietBuild(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    return Scaffold(
      backgroundColor: phone ? d.grouped : d.base,
      body: SafeArea(bottom: false, child: phone ? _quietPhone(context) : _quietWide(context)),
    );
  }

  Widget _quietMessage(BuildContext context) {
    final p = context.pai;
    if (!_loaded) {
      return const Padding(
        padding: EdgeInsets.only(top: 24),
        child: Center(child: CircularProgressIndicator(strokeWidth: 2)),
      );
    }
    return Padding(
      padding: const EdgeInsets.fromLTRB(4, 8, 4, 8),
      child: Text(
        _error ?? 'No agents yet. Give one a goal and it works on it step by step, even while you do something else.',
        key: Key(_error != null ? 'agents-error' : 'agents-empty'),
        style: TextStyle(fontSize: 13.5, height: 1.4, color: _error != null ? p.red : p.muted),
      ),
    );
  }

  // ------------------------------------------------------------------ desktop

  Widget _quietWide(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final selected = _quietSelected;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        PaiPageHeader(
          title: 'Agents',
          actions: [
            if (widget.onOpenTerminal != null)
              PaiPillButton(
                key: const Key('open-terminal'),
                label: 'Terminal',
                glyph: PaiGlyphs.terminal,
                filled: false,
                outlined: true,
                radius: 8,
                onPressed: widget.onOpenTerminal,
              ),
            PaiPillButton(
              key: const Key('new-agent'),
              label: 'Start agent',
              glyph: PaiGlyphs.plus,
              radius: 8,
              onPressed: _quietStart,
            ),
          ],
        ),
        Expanded(
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Container(
                width: 380,
                decoration: BoxDecoration(
                  border: Border(right: BorderSide(color: d.hairline)),
                ),
                child: RefreshIndicator(
                  onRefresh: _load,
                  child: ListView(
                    key: const Key('agents-list'),
                    padding: const EdgeInsets.fromLTRB(18, 20, 18, 24),
                    children: [
                      if (_agents.isEmpty)
                        _quietMessage(context)
                      else ...[
                        if (_error != null) _quietMessage(context),
                        Container(
                          clipBehavior: Clip.antiAlias,
                          decoration: BoxDecoration(
                            color: d.grouped,
                            borderRadius: BorderRadius.circular(12),
                            border: Border.all(color: d.hairline),
                          ),
                          child: Column(
                            children: [
                              for (var i = 0; i < _agents.length; i++) ...[
                                if (i > 0) Divider(height: 1, thickness: 1, indent: 54, color: d.hairline),
                                _quietWideRow(context, _agents[i], _agents[i].id == selected?.id),
                              ],
                            ],
                          ),
                        ),
                      ],
                      Padding(
                        padding: const EdgeInsets.fromLTRB(4, 14, 4, 0),
                        child: Text(_agentsNote, style: TextStyle(fontSize: 12.5, height: 1.45, color: p.muted)),
                      ),
                    ],
                  ),
                ),
              ),
              Expanded(
                child: selected == null
                    ? Center(
                        child: Text(
                          'Start an agent to see what it does here.',
                          style: TextStyle(fontSize: 13.5, color: p.muted),
                        ),
                      )
                    : AgentDetailScreen(
                        key: ValueKey('agent-pane-${selected.id}'),
                        service: widget.service,
                        initial: selected,
                        embedded: true,
                        onChanged: _load,
                      ),
              ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _quietWideRow(BuildContext context, AgentRunInfo a, bool selected) {
    final d = context.design;
    final p = context.pai;
    final (label, color) = quietAgentState(context, a);
    return Material(
      color: selected ? d.selection : Colors.transparent,
      child: InkWell(
        key: Key('agent-${a.id}'),
        hoverColor: d.field,
        onTap: () => _set(() => _quietSelectedId = a.id),
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 11),
          child: Row(
            children: [
              PaiTile(PaiGlyphs.agents, color: quietAgentTile(a)),
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      children: [
                        Expanded(
                          child: Text(
                            a.name.isEmpty ? a.goal : a.name,
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600, color: p.strong),
                          ),
                        ),
                        const SizedBox(width: 10),
                        Text(
                          label,
                          key: Key('agent-state-${a.id}'),
                          style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: color),
                        ),
                      ],
                    ),
                    const SizedBox(height: 1),
                    Text(
                      quietAgentLine(a),
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(fontSize: 12.5, color: p.muted),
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

  // ------------------------------------------------------------------ phone

  Widget _quietPhone(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final canPop = Navigator.of(context).canPop();
    final waiting = _agents.where((a) => a.state == AgentRunState.waitingUser).firstOrNull;
    final working = _agents.where((a) => a.state.isActive && a.id != waiting?.id).toList();
    final earlier = _agents.where((a) => !a.state.isActive).toList();
    Widget label(String text) => Padding(
      padding: const EdgeInsets.fromLTRB(16, 18, 16, 7),
      child: Text(
        text,
        style: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: p.muted),
      ),
    );
    Widget row(AgentRunInfo a) {
      final (text, color) = quietAgentState(context, a);
      final active = a.state.isActive;
      return PaiRow(
        key: Key('agent-${a.id}'),
        title: a.name.isEmpty ? a.goal : a.name,
        strong: true,
        subtitle: active
            ? null
            : (a.state == AgentRunState.cancelled ? quietAgentLine(a) : '$text · ${quietAgentLine(a)}'),
        below: active
            ? Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(quietAgentLine(a), style: TextStyle(fontSize: 13, color: p.muted)),
                  if (a.state != AgentRunState.paused) ...[
                    const SizedBox(height: 6),
                    LinearProgressIndicator(
                      minHeight: 4,
                      borderRadius: BorderRadius.circular(2),
                      color: d.accent,
                      backgroundColor: d.hairline,
                    ),
                  ],
                ],
              )
            : null,
        leading: PaiTile(PaiGlyphs.agents, color: quietAgentTile(a), size: 32),
        trailing: active ? null : quietAgentPill(context, text, color),
        chevron: active,
        onTap: () => _open(a),
      );
    }

    return RefreshIndicator(
      onRefresh: _load,
      child: ListView(
        key: const Key('agents-list'),
        padding: const EdgeInsets.fromLTRB(20, 0, 20, 28),
        children: [
          Row(
            children: [
              if (canPop) _quietBack(context) else const SizedBox(height: 44),
              const Spacer(),
              PaiIconButton(
                key: const Key('new-agent'),
                glyph: PaiGlyphs.plus,
                tooltip: 'Start agent',
                iconSize: 22,
                onPressed: _quietStart,
              ),
            ],
          ),
          const PaiLargeTitle('Agents'),
          const SizedBox(height: 14),
          if (_agents.isEmpty) _quietMessage(context),
          if (waiting != null) _quietQuestion(context, waiting),
          if (working.isNotEmpty) ...[
            label('Working'),
            PaiGroup(children: [for (final a in working) row(a)]),
          ],
          if (earlier.isNotEmpty) ...[
            label('Earlier'),
            PaiGroup(children: [for (final a in earlier) row(a)]),
          ],
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 14, 16, 0),
            child: Text(
              'Agents work through several steps on their own and ask when they need you. Turn the Agent plugin on '
              'in Capabilities.',
              style: TextStyle(fontSize: 13, height: 1.45, color: p.muted),
            ),
          ),
        ],
      ),
    );
  }

  Widget _quietBack(BuildContext context) {
    final d = context.design;
    return Semantics(
      button: true,
      label: 'Back to More',
      excludeSemantics: true,
      child: InkWell(
        key: const Key('agents-back'),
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
                'More',
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.w500, color: d.accentText),
              ),
            ],
          ),
        ),
      ),
    );
  }

  /// The phone's card for the agent waiting on the user: its question and an answer box.
  Widget _quietQuestion(BuildContext context, AgentRunInfo a) {
    final d = context.design;
    final p = context.pai;
    return Container(
      key: Key('agent-question-${a.id}'),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: d.raised,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: p.amber.withValues(alpha: 0.5)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              quietAgentPill(context, 'Needs your answer', p.amber),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  a.name.isEmpty ? a.goal : a.name,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(fontSize: 13, color: p.muted),
                ),
              ),
            ],
          ),
          const SizedBox(height: 10),
          Text(
            a.pendingQuestion ?? 'The agent is waiting for you.',
            style: TextStyle(fontSize: 16, height: 1.4, color: p.strong),
          ),
          const SizedBox(height: 12),
          Container(
            height: 44,
            padding: const EdgeInsets.only(left: 16, right: 4),
            decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(22)),
            child: Row(
              children: [
                Expanded(
                  child: TextField(
                    key: const Key('agent-answer'),
                    controller: _quietAnswer,
                    textAlignVertical: TextAlignVertical.center,
                    style: TextStyle(fontSize: 16, color: p.strong),
                    onSubmitted: (_) => _quietAnswerSend(a),
                    decoration: InputDecoration(
                      isCollapsed: true,
                      filled: false,
                      hintText: 'Your answer',
                      hintStyle: TextStyle(fontSize: 16, color: p.faint),
                      border: InputBorder.none,
                      enabledBorder: InputBorder.none,
                      focusedBorder: InputBorder.none,
                    ),
                  ),
                ),
                PaiIconButton(
                  key: const Key('agent-answer-send'),
                  glyph: PaiGlyphs.send,
                  tooltip: 'Send',
                  filled: true,
                  size: 34,
                  iconSize: 16,
                  onPressed: _quietSending ? null : () => _quietAnswerSend(a),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}
