// lib/overlay/overlay_controller.dart
//
// Feeds the Android floating PAI button (an Accessibility-Service overlay, see
// android/.../accessibility/PaiOverlay.kt) and handles what the user taps on it.
//
// The native side never holds credentials: this class owns the API calls. It
//   * polls what an agent is doing and whether a task waits for the user's approval,
//   * pushes a small summary to the panel (`setState`),
//   * and carries out the panel's taps: Approve once / Deny / Stop agent / Talk.
//
// Approve from the panel acts on exactly the task shown (re-checked against the server first). The panel offers
// once / this session (optionally with the agent's other tools) / always, but only the scopes the SERVER
// allows for that task; the choice is validated again here against the task's own confirmation, and the
// server enforces the limits a third time. Anything not allowed falls back to "once".
import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/widgets.dart' show AppLifecycleState, WidgetsBinding;
import 'package:flutter/services.dart';

import '../agents/agent_service.dart';
import '../plugins/permissions/permission_models.dart';
import '../tasks/task.dart';
import '../tasks/task_service.dart';

/// What the panel shows. Equatable by value so an unchanged poll sends nothing.
@immutable
class OverlaySummary {
  const OverlaySummary({required this.status, this.agentId, this.agentActive = false, this.approval});

  final String status;
  final String? agentId;
  final bool agentActive;
  final Map<String, String>? approval; // taskId, title, detail, risk

  Map<String, Object?> toMap() => {
    'status': status,
    'agentId': agentId,
    'agentActive': agentActive,
    'approval': approval,
  };

  @override
  bool operator ==(Object other) =>
      other is OverlaySummary &&
      other.status == status &&
      other.agentId == agentId &&
      other.agentActive == agentActive &&
      mapEquals(other.approval, approval);

  @override
  int get hashCode =>
      Object.hash(status, agentId, agentActive, approval?.entries.map((e) => '${e.key}${e.value}').join());
}

/// Pure: what to show for these agents and waiting tasks.
OverlaySummary summarize(
  List<AgentRunInfo> agents,
  List<Task> waiting, {
  String? thisDeviceId,
  bool appInForeground = false,
}) {
  // The agent that matters most: waiting for the user, then running, then paused.
  int rank(AgentRunInfo a) => switch (a.state) {
    AgentRunState.waitingUser => 0,
    AgentRunState.running || AgentRunState.pending => 1,
    AgentRunState.paused => 2,
    _ => 9,
  };
  final active = agents.where((a) => a.state.isActive).toList()..sort((a, b) => rank(a).compareTo(rank(b)));
  final agent = active.isEmpty ? null : active.first;

  String status;
  if (agent == null) {
    status = 'No agent is running';
  } else {
    final what = agent.goal.isEmpty ? agent.name : agent.goal;
    status = switch (agent.state) {
      AgentRunState.waitingUser => 'Waiting for your answer: ${agent.pendingQuestion ?? what}',
      AgentRunState.paused => agent.pausedByDeviceLoss ? 'Paused (device was offline): $what' : 'Paused: $what',
      _ => 'Working on: $what (step ${agent.steps})',
    };
  }

  Map<String, String>? approval;
  // Only the device that made the request is asked, and only here when the app is NOT in front: with the app
  // open, its own approval dialog is the one place to answer (never both at once).
  final pending = appInForeground
      ? const <Task>[]
      : waiting.where((t) => t.awaitingConfirmation && t.confirmation!.isForDevice(thisDeviceId)).toList();
  if (pending.isNotEmpty) {
    final t = pending.first;
    final c = t.confirmation!;
    approval = {
      'taskId': t.id,
      'title': _friendly(c.capability),
      'detail': [for (final p in c.parametersSummary.take(3)) '${p.name}: ${p.valuePreview}'].join('\n'),
      'risk': c.risk.name,
      'scopes': [for (final sc in c.allowedScopes) sc.name].join(','),
      'agentTools': c.agentTools.isNotEmpty ? 'true' : 'false',
    };
  }
  return OverlaySummary(status: status, agentId: agent?.id, agentActive: agent != null, approval: approval);
}

String _friendly(String capability) => capability.replaceAll('.', ' › ');

class OverlayController {
  OverlayController({
    required this.agents,
    required this.tasks,
    required this.openVoice,
    this.thisDeviceId,
    this.appInForeground = _defaultForeground,
    this.askedElsewhere,
    MethodChannel? channel,
    this.activeEvery = const Duration(seconds: 3),
    this.idleEvery = const Duration(seconds: 10),
  }) : _channel = channel ?? const MethodChannel('pai/overlay');

  final AgentService agents;
  final TaskService tasks;

  /// Opens the voice screen (the microphone needs the app in the foreground).
  final Future<void> Function() openVoice;

  /// This device's id (to ignore approvals other devices asked for) and whether the app is in front.
  final String? Function()? thisDeviceId;
  final bool Function() appInForeground;

  /// The task a voice call's own pop-up is already asking about: the panel does not ask a second time.
  final String? Function()? askedElsewhere;
  static bool _defaultForeground() {
    final s = WidgetsBinding.instance.lifecycleState;
    return s == null || s == AppLifecycleState.resumed;
  }

  /// The app went to / came back from the background: re-decide at once who shows the approval.
  void appLifecycleChanged() => unawaited(_poll());
  final Duration activeEvery;
  final Duration idleEvery;

  final MethodChannel _channel;
  Timer? _timer;
  bool _running = false;
  bool _busy = false;
  OverlaySummary? _last;

  /// Called when the user taps "End voice" on the panel (a wake-word voice turn running in the background).
  VoidCallback? onVoiceEnd;

  /// Shows a background voice turn in the panel (phase: listening | thinking | speaking). The panel opens by itself.
  Future<void> showVoice(String phase, String heard) async {
    try {
      await _channel.invokeMethod<void>('setVoice', {'phase': phase, 'heard': heard});
    } catch (_) {}
  }

  Future<void> clearVoice() async {
    try {
      await _channel.invokeMethod<void>('setVoice', <String, Object?>{});
    } catch (_) {}
  }

  /// Whether the floating button is switched on (the native side stores the user's choice).
  Future<bool> isEnabled() async => (await _channel.invokeMethod<bool>('isEnabled')) ?? true;
  Future<void> setEnabled(bool on) => _channel.invokeMethod<void>('setEnabled', {'enabled': on});

  void start() {
    if (_running) return;
    _running = true;
    _channel.setMethodCallHandler(_onCall);
    unawaited(_poll());
  }

  void stop() {
    _running = false;
    _timer?.cancel();
    _channel.setMethodCallHandler(null);
    _last = null;
  }

  Future<dynamic> _onCall(MethodCall call) async {
    if (call.method != 'action') return null;
    final a = Map<String, Object?>.from(call.arguments as Map);
    await handleAction(a['action']?.toString() ?? '', a);
    return null;
  }

  /// A tap on the panel. Never throws: the panel must not break the app.
  @visibleForTesting
  Future<void> handleAction(String action, Map<String, Object?> args) async {
    try {
      switch (action) {
        case 'approve':
        case 'deny':
          final id = args['taskId']?.toString();
          if (id == null) return;
          // Only act on a task the server still has waiting for approval (never on a stale panel).
          final waiting = await tasks.getTasks(status: 'paused');
          final stillWaiting = waiting.any((t) => t.id == id && t.awaitingConfirmation);
          if (!stillWaiting) break;
          if (action == 'approve') {
            final task = waiting.firstWhere((t) => t.id == id);
            await tasks.confirm(
              id,
              decisionFor(task.confirmation!, args['scope']?.toString(), args['agentTools'] == true),
            );
          } else {
            await tasks.deny(id);
          }
        case 'stop':
          final id = args['agentId']?.toString();
          if (id != null) await agents.cancel(id);
        case 'talk':
          await openVoice();
        case 'voice_end':
          onVoiceEnd?.call();
      }
    } catch (e) {
      debugPrint('[OverlayController] $action failed: $e');
    }
    await _poll();
  }

  /// The decision for a panel tap: the requested scope only if the server allows it for this task, else "once".
  @visibleForTesting
  static ConfirmationDecision decisionFor(ConfirmationRequest c, String? scope, bool agentTools) {
    if (scope == 'session' && c.allows(ConfirmationScope.session)) {
      return ConfirmationDecision.session(binding: c.defaultBinding, agentTools: agentTools && c.agentTools.isNotEmpty);
    }
    if (scope == 'always' && c.allows(ConfirmationScope.always)) {
      return ConfirmationDecision.always(binding: c.defaultBinding);
    }
    return const ConfirmationDecision.once();
  }

  Future<void> _poll() async {
    if (!_running || _busy) return;
    _busy = true;
    var next = idleEvery;
    try {
      final results = await Future.wait([agents.list(), tasks.getTasks(status: 'paused')]);
      final s = summarize(
        results[0] as List<AgentRunInfo>,
        [
          for (final t in results[1] as List<Task>)
            if (t.id != askedElsewhere?.call()) t,
        ],
        thisDeviceId: thisDeviceId?.call(),
        appInForeground: appInForeground(),
      );
      if (s != _last) {
        _last = s;
        await _channel.invokeMethod<void>('setState', s.toMap());
      }
      if (s.agentActive || s.approval != null) next = activeEvery;
    } catch (e) {
      debugPrint('[OverlayController] poll failed: $e');
    } finally {
      _busy = false;
      if (_running) {
        _timer?.cancel();
        _timer = Timer(next, _poll);
      }
    }
  }
}
