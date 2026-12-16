part of 'agent_detail_screen.dart';

// The quiet look's agent (boards Agents and PhoneAgents, PAI-FE-011): the agent's tile, name, state and goal with
// Pause / Resume / Stop, the live transcript (thoughts, tool calls in a code box, results), and the question it waits
// on as a tinted card with an answer box. The same page is the pane beside the list on wide screens.

/// What a transcript line is called and its icon.
(String, PaiGlyph) _eventHead(AgentLogEvent e) => switch (e.kind) {
  'thought' => ('Thought', PaiGlyphs.info),
  'action' => ('Tool call', PaiGlyphs.terminal),
  'observation' => (e.data['ok'] == false ? 'Result · failed' : 'Result', PaiGlyphs.check),
  'message' => ('Message', PaiGlyphs.assistant),
  'question' => ('Question', PaiGlyphs.help),
  'user' => ('You', PaiGlyphs.send),
  'final' => ('Answer', PaiGlyphs.check),
  'error' => ('Error', PaiGlyphs.error),
  _ => (e.kind, PaiGlyphs.info),
};

/// A tool call as one line: `files.list path=~/Downloads`.
String _callLine(AgentLogEvent e) {
  final args = e.data['args'];
  final parts = [
    if (args is Map)
      for (final a in args.entries) '${a.key}=${a.value is String ? a.value : _compact(a.value)}',
  ];
  return [e.data['tool']?.toString() ?? '', ...parts].join(' ');
}

String _compact(Object? v) => v is Map || v is List ? v.toString() : '$v';

extension _QuietAgentDetail on _AgentDetailScreenState {
  Widget _quietBuild(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    final body = Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (!widget.embedded) _quietTopBar(context, phone),
        _quietHead(context, phone),
        Expanded(child: _quietTranscript(context, phone)),
        if (_agent.state.isActive && _agent.pendingQuestion == null) _quietSayBox(context, phone),
      ],
    );
    if (widget.embedded) return Material(color: d.grouped, child: body);
    return Scaffold(
      backgroundColor: phone ? d.grouped : d.base,
      body: SafeArea(bottom: false, child: body),
    );
  }

  Widget _quietTopBar(BuildContext context, bool phone) {
    final d = context.design;
    return Padding(
      padding: EdgeInsets.fromLTRB(phone ? 14 : 20, phone ? 0 : 8, phone ? 8 : 20, 0),
      child: Row(
        children: [
          Semantics(
            button: true,
            label: 'Back to Agents',
            excludeSemantics: true,
            child: InkWell(
              key: const Key('agent-back'),
              borderRadius: BorderRadius.circular(8),
              onTap: () => Navigator.of(context).maybePop(),
              child: SizedBox(
                height: 44,
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    PaiIcon(
                      PaiGlyphs.chevronLeft,
                      size: phone ? 22 : 15,
                      color: d.accentText,
                      strokeWidth: phone ? 2.2 : 2,
                    ),
                    const SizedBox(width: 2),
                    Text(
                      'Agents',
                      style: TextStyle(fontSize: phone ? 16 : 13, fontWeight: FontWeight.w500, color: d.accentText),
                    ),
                  ],
                ),
              ),
            ),
          ),
          const Spacer(),
        ],
      ),
    );
  }

  List<Widget> _controls(BuildContext context) {
    final p = context.pai;
    final d = context.design;
    final paused = _agent.state == AgentRunState.paused;
    final active = _agent.state.isActive;
    Widget button(String label, Key key, VoidCallback onTap, {Color? color}) => OutlinedButton(
      key: key,
      style: OutlinedButton.styleFrom(
        minimumSize: const Size(0, 32),
        padding: const EdgeInsets.symmetric(horizontal: 14),
        backgroundColor: d.raised,
        side: BorderSide(color: d.hairlineStrong),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
      ),
      onPressed: onTap,
      child: Text(
        label,
        style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: color ?? p.strong),
      ),
    );
    return [
      if (active && !paused) button('Pause', const Key('agent-pause'), () => _do(widget.service.pause)),
      if (paused) button('Resume', const Key('agent-resume'), () => _do(widget.service.resume)),
      if (active) button('Stop', const Key('agent-stop'), () => _do(widget.service.cancel), color: p.red),
    ];
  }

  Widget _quietHead(BuildContext context, bool phone) {
    final d = context.design;
    final p = context.pai;
    final (label, color) = quietAgentState(context, _agent);
    final controls = _controls(context);
    final title = _agent.name.isEmpty ? _agent.goal : _agent.name;
    return Container(
      padding: EdgeInsets.fromLTRB(phone ? 20 : 28, phone ? 6 : 22, phone ? 20 : 28, phone ? 14 : 18),
      decoration: BoxDecoration(
        color: phone ? null : d.base,
        border: phone ? null : Border(bottom: BorderSide(color: d.hairline)),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          PaiTile(PaiGlyphs.agents, color: quietAgentTile(_agent), size: phone ? 40 : 44),
          const SizedBox(width: 14),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Wrap(
                  spacing: 10,
                  runSpacing: 4,
                  crossAxisAlignment: WrapCrossAlignment.center,
                  children: [
                    Text(
                      title,
                      key: const Key('agent-title'),
                      style: TextStyle(
                        fontSize: phone ? 20 : 21,
                        fontWeight: FontWeight.w700,
                        letterSpacing: -0.4,
                        color: p.strong,
                      ),
                    ),
                    quietAgentPill(context, label, color),
                  ],
                ),
                const SizedBox(height: 4),
                Text(
                  'Goal: ${_agent.goal}',
                  maxLines: 3,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(fontSize: 14, height: 1.4, color: p.muted),
                ),
                if (_error != null)
                  Padding(
                    padding: const EdgeInsets.only(top: 4),
                    child: Text(_error!, style: TextStyle(fontSize: 13, color: p.red)),
                  ),
                if (phone && controls.isNotEmpty) ...[const SizedBox(height: 10), Wrap(spacing: 8, children: controls)],
              ],
            ),
          ),
          if (!phone && controls.isNotEmpty) ...[const SizedBox(width: 12), Wrap(spacing: 8, children: controls)],
        ],
      ),
    );
  }

  Widget _quietTranscript(BuildContext context, bool phone) {
    final p = context.pai;
    final question = _agent.pendingQuestion;
    return ListView(
      key: const Key('agent-transcript'),
      controller: _scroll,
      padding: EdgeInsets.fromLTRB(phone ? 20 : 28, phone ? 4 : 20, phone ? 20 : 28, 24),
      children: [
        Text(
          'Live transcript',
          style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.muted),
        ),
        const SizedBox(height: 10),
        if (_events.isEmpty)
          Text(
            'Nothing yet.',
            key: const Key('agent-nothing'),
            style: TextStyle(fontSize: 13.5, color: p.muted),
          )
        else
          for (final e in _events) _quietEvent(context, e),
        if (question != null) ...[const SizedBox(height: 8), _quietQuestionCard(context, question)],
      ],
    );
  }

  Widget _quietEvent(BuildContext context, AgentLogEvent e) {
    final d = context.design;
    final p = context.pai;
    final (head, glyph) = _eventHead(e);
    final failed = e.kind == 'error' || (e.kind == 'observation' && e.data['ok'] == false);
    final text = e.kind == 'action' ? _callLine(e) : (e.summary ?? '');
    final shown = text.length > 600 ? '${text.substring(0, 600)}…' : text;
    return Padding(
      padding: const EdgeInsets.only(bottom: 12),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Container(
            width: 22,
            height: 22,
            alignment: Alignment.center,
            decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(6)),
            child: PaiIcon(glyph, size: 13, color: failed ? p.red : p.muted),
          ),
          const SizedBox(width: 10),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  head,
                  style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: failed ? p.red : p.muted),
                ),
                const SizedBox(height: 3),
                if (e.kind == 'action')
                  Container(
                    width: double.infinity,
                    padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 9),
                    decoration: BoxDecoration(
                      color: d.raised,
                      borderRadius: BorderRadius.circular(8),
                      border: Border.all(color: d.hairline),
                    ),
                    child: Text(shown, style: PaiText.mono(size: 13, color: p.strong)),
                  )
                else
                  Text(shown, style: TextStyle(fontSize: 14, height: 1.4, color: failed ? p.red : p.strong)),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _answerField(BuildContext context, String hint) {
    final d = context.design;
    final p = context.pai;
    OutlineInputBorder b(Color c, [double w = 1]) => OutlineInputBorder(
      borderRadius: BorderRadius.circular(8),
      borderSide: BorderSide(color: c, width: w),
    );
    return Row(
      children: [
        Expanded(
          child: TextField(
            key: const Key('say-box'),
            controller: _say,
            style: TextStyle(fontSize: 14, color: p.strong),
            onSubmitted: (_) => _send(),
            decoration: InputDecoration(
              isDense: true,
              hintText: hint,
              hintStyle: TextStyle(fontSize: 14, color: p.faint),
              filled: true,
              fillColor: d.raised,
              contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 11),
              border: b(d.hairlineStrong),
              enabledBorder: b(d.hairlineStrong),
              focusedBorder: b(d.accent, 1.5),
            ),
          ),
        ),
        const SizedBox(width: 8),
        PaiPillButton(key: const Key('say-send'), label: 'Send', radius: 8, height: 38, onPressed: _send),
      ],
    );
  }

  Widget _quietQuestionCard(BuildContext context, String question) {
    final p = context.pai;
    return Container(
      key: const Key('pending-question'),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: p.amber.withValues(alpha: 0.09),
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: p.amber.withValues(alpha: 0.4)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(
            'Needs your answer',
            style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.amber),
          ),
          const SizedBox(height: 8),
          Text(
            question,
            style: TextStyle(fontSize: 14.5, height: 1.45, fontWeight: FontWeight.w500, color: p.strong),
          ),
          const SizedBox(height: 12),
          _answerField(context, 'Type your answer'),
        ],
      ),
    );
  }

  Widget _quietSayBox(BuildContext context, bool phone) {
    final d = context.design;
    return Container(
      padding: EdgeInsets.fromLTRB(phone ? 20 : 28, 10, phone ? 20 : 28, phone ? 14 : 16),
      decoration: BoxDecoration(
        border: Border(top: BorderSide(color: d.hairline)),
      ),
      child: SafeArea(top: false, child: _answerField(context, 'Tell the agent something')),
    );
  }
}
