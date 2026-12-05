// lib/agents/agent_recovery.dart
//
// When the app is opened (or comes back to the foreground) and an agent is still alive on the server,
// ask the user what to do with it instead of letting it run, or sit paused, unseen:
//   "An agent was working on <goal>. Continue / Stop".
// Each (agent, state) is asked about once per app run, so a dismissed prompt does not nag.
import 'package:flutter/material.dart';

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
  static List<AgentRunInfo> needingDecision(List<AgentRunInfo> all) =>
      [for (final a in all) if (a.state.isActive) a];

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
          _asked.remove(key);                          // no screen yet: ask again on the next check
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
      debugPrint('[AgentRecovery] check failed: $e');   // never break the app over this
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
        TextButton(
          onPressed: () => Navigator.of(ctx).pop(RecoveryChoice.later),
          child: const Text('Ask later'),
        ),
        FilledButton(
          key: const Key('agent-recovery-continue'),
          onPressed: () => Navigator.of(ctx).pop(RecoveryChoice.keepGoing),
          child: Text(paused ? 'Continue' : 'Keep going'),
        ),
      ],
    ),
  );
}
