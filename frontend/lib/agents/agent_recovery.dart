// lib/agents/agent_recovery.dart
//
// When the app is opened (or comes back to the foreground) and an agent is still alive on the server,
// ask the user what to do with it instead of letting it run, or sit paused, unseen:
//   "An agent was working on <goal>. Continue / Stop".
// Each (agent, state) is asked about once per app run, so a dismissed prompt does not nag.
import 'package:flutter/material.dart';

import '../ui/theme/theme.dart';
import '../ui/widgets/pai/pai.dart';
import 'agent_service.dart';

enum RecoveryChoice { keepGoing, stop, later }

class AgentRecovery {
  AgentRecovery({required this.service, required this.navigatorKey, this.ask});

  final AgentService service;
  final GlobalKey<NavigatorState> navigatorKey;

  /// Injectable for tests; production shows [showAgentRecoveryDialog].
  final Future<RecoveryChoice?> Function(AgentRunInfo agent)? ask;

  final Set<String> _asked = {};
  bool _checking = false;

  /// Agents worth asking about: paused (by the server because the device went offline, or by the user),
  /// waiting for the user's answer, or still running while the app was away.
  static List<AgentRunInfo> needingDecision(List<AgentRunInfo> all) => [
    for (final a in all)
      if (a.state.isActive) a,
  ];

  Future<void> check() async {
    if (_checking) return;
    _checking = true;
    try {
      final agents = needingDecision(await service.list());
      for (final a in agents) {
        final key = '${a.id}:${a.state.name}';
        if (!_asked.add(key)) continue;
        final context = navigatorKey.currentContext;
        if (context == null || !context.mounted) {
          _asked.remove(key); // no screen yet: ask again on the next check
          return;
        }
        final choice = await (ask != null ? ask!(a) : showAgentRecoveryDialog(context, a));
        switch (choice) {
          case RecoveryChoice.stop:
            await service.cancel(a.id);
          case RecoveryChoice.keepGoing:
            if (a.state == AgentRunState.paused) await service.resume(a.id);
          case RecoveryChoice.later || null:
            break;
        }
      }
    } catch (e) {
      debugPrint('[AgentRecovery] check failed: $e'); // never break the app over this
    } finally {
      _checking = false;
    }
  }
}

String recoveryMessage(AgentRunInfo a) {
  final what = a.goal.isEmpty ? a.name : a.goal;
  if (a.pausedByDeviceLoss) {
    return 'PAI paused an agent when this device went offline.\n\n“$what”\n\nContinue where it left off, or stop it?';
  }
  return switch (a.state) {
    AgentRunState.waitingUser => 'An agent is waiting for your answer:\n\n“${a.pendingQuestion ?? what}”',
    AgentRunState.paused => 'An agent is paused:\n\n“$what”\n\nContinue it, or stop it?',
    _ => 'An agent is still working on:\n\n“$what”\n\nLet it keep going, or stop it?',
  };
}

Future<RecoveryChoice?> showAgentRecoveryDialog(BuildContext context, AgentRunInfo a) {
  final paused = a.state == AgentRunState.paused;
  if (!context.design.brackets) {
    return showPaiDialog<RecoveryChoice>(
      context,
      dismissible: false,
      maxWidth: 460,
      builder: (_) => QuietAgentRecovery(agent: a),
    );
  }
  return showDialog<RecoveryChoice>(
    context: context,
    barrierDismissible: false,
    builder: (ctx) => AlertDialog(
      key: const Key('agent-recovery'),
      title: Text(a.pausedByDeviceLoss ? 'Agent recovered' : 'Agent still running'),
      content: Text(recoveryMessage(a)),
      actions: [
        TextButton(
          key: const Key('agent-recovery-stop'),
          onPressed: () => Navigator.of(ctx).pop(RecoveryChoice.stop),
          child: const Text('Stop it'),
        ),
        TextButton(onPressed: () => Navigator.of(ctx).pop(RecoveryChoice.later), child: const Text('Ask later')),
        FilledButton(
          key: const Key('agent-recovery-continue'),
          onPressed: () => Navigator.of(ctx).pop(RecoveryChoice.keepGoing),
          child: Text(paused ? 'Continue' : 'Keep going'),
        ),
      ],
    ),
  );
}

/// Board AgentRecovery / PhoneAgentRecovery: the agent's tile and state, what happened, its goal quoted, how far it
/// got, the question, then Stop it (red, on the left) / Ask later / Continue; stacked on a phone with Stop it last.
class QuietAgentRecovery extends StatelessWidget {
  const QuietAgentRecovery({super.key, required this.agent});
  final AgentRunInfo agent;

  @override
  Widget build(BuildContext context) {
    final a = agent;
    final pai = context.pai;
    final d = context.design;
    final phone = paiIsPhone(context);
    final paused = a.state == AgentRunState.paused;
    final what = a.goal.isEmpty ? a.name : a.goal;
    final (title, lead, question) = switch (a.state) {
      _ when a.pausedByDeviceLoss => (
        'Agent recovered',
        'PAI paused an agent when this device went offline.',
        'Continue where it left off, or stop it?',
      ),
      AgentRunState.waitingUser => ('Agent still running', 'An agent is waiting for your answer.', null),
      AgentRunState.paused => ('Agent still running', 'An agent is paused.', 'Continue it, or stop it?'),
      _ => ('Agent still running', 'An agent is still working.', 'Let it keep going, or stop it?'),
    };
    final (pill, pillColor) = switch (a.state) {
      AgentRunState.paused => ('Paused', pai.amber),
      AgentRunState.waitingUser => ('Needs your answer', pai.amber),
      _ => ('Working', d.accentText),
    };
    final quoted = a.state == AgentRunState.waitingUser ? (a.pendingQuestion ?? what) : what;
    final meta = [if (a.steps > 0) 'Step ${a.steps}', if (phone) pill.toLowerCase()].join(' · ');
    final align = phone ? CrossAxisAlignment.center : CrossAxisAlignment.start;
    final textAlign = phone ? TextAlign.center : TextAlign.start;
    return PaiDialogBody(
      key: const Key('agent-recovery'),
      crossAxisAlignment: align,
      primary: PaiDialogAction(
        paused ? 'Continue' : 'Keep going',
        () => Navigator.of(context).pop(RecoveryChoice.keepGoing),
        key: const Key('agent-recovery-continue'),
      ),
      secondary: PaiDialogAction('Ask later', () => Navigator.of(context).pop(RecoveryChoice.later)),
      leading: PaiDialogAction(
        'Stop it',
        () => Navigator.of(context).pop(RecoveryChoice.stop),
        key: const Key('agent-recovery-stop'),
        danger: true,
      ),
      children: [
        if (phone)
          const PaiTile(PaiGlyphs.agents, color: PaiTileColors.purple, size: 52)
        else
          Row(
            children: [
              const PaiTile(PaiGlyphs.agents, color: PaiTileColors.purple, size: 36),
              const SizedBox(width: 10),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 3),
                decoration: BoxDecoration(
                  color: pillColor.withValues(alpha: 0.14),
                  borderRadius: BorderRadius.circular(20),
                ),
                child: Text(
                  pill,
                  style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w700, color: pillColor),
                ),
              ),
            ],
          ),
        SizedBox(height: phone ? 16 : 14),
        Text(
          title,
          textAlign: textAlign,
          style: TextStyle(fontSize: phone ? 22 : 20, fontWeight: FontWeight.w700, color: pai.strong),
        ),
        const SizedBox(height: 8),
        Text(
          lead,
          textAlign: textAlign,
          style: TextStyle(fontSize: 14.5, height: 1.45, color: pai.muted),
        ),
        const SizedBox(height: 14),
        Container(
          width: double.infinity,
          padding: const EdgeInsets.fromLTRB(14, 10, 14, 10),
          decoration: BoxDecoration(
            color: d.grouped,
            border: Border(left: BorderSide(color: d.accent, width: 3)),
          ),
          child: Text(
            quoted,
            key: const Key('agent-recovery-goal'),
            style: TextStyle(fontSize: phone ? 16 : 14.5, height: 1.4, color: pai.strong),
          ),
        ),
        if (meta.isNotEmpty) ...[
          const SizedBox(height: 12),
          Text(
            meta,
            textAlign: textAlign,
            style: TextStyle(fontSize: 13, color: pai.muted),
          ),
        ],
        if (question != null && !phone) ...[
          const SizedBox(height: 12),
          Text(question, style: TextStyle(fontSize: 14.5, color: pai.muted)),
        ],
      ],
    );
  }
}
