import 'package:flutter/material.dart';

import '../../tasks/request_timeline.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';

/// The visual status of a plan step.
HudStatus hudStatusForStep(PlanStepState state) => switch (state) {
  PlanStepState.pending => HudStatus.queued,
  PlanStepState.running => HudStatus.running,
  PlanStepState.completed => HudStatus.completed,
  PlanStepState.failed => HudStatus.failed,
  PlanStepState.cancelled ||
  PlanStepState.interrupted ||
  PlanStepState.superseded ||
  PlanStepState.notRun => HudStatus.cancelled,
  PlanStepState.unknown => HudStatus.info,
};

/// A request's steps, stage by stage: what each step is, whether it ran, and where.
///
/// Loads through [load] once. A failure says so plainly and offers a retry instead of showing an empty list, and a
/// request the server has no plan for says "no steps recorded". The device line only appears for a step whose task
/// the app knows, so a device is never guessed.
class RequestTimelineView extends StatefulWidget {
  /// Creates the view.
  const RequestTimelineView({super.key, required this.load, this.deviceName, this.onOpenTask});

  /// Fetches the timeline.
  final Future<RequestTimeline> Function() load;

  /// A device's display name by id; the id itself is shown when this is null or returns null.
  final String? Function(String? id)? deviceName;

  /// Opens the task with this id.
  final ValueChanged<String>? onOpenTask;

  @override
  State<RequestTimelineView> createState() => _RequestTimelineViewState();
}

class _RequestTimelineViewState extends State<RequestTimelineView> {
  RequestTimeline? _timeline;
  bool _failed = false;
  bool _loading = true;

  @override
  void initState() {
    super.initState();
    _fetch();
  }

  Future<void> _fetch() async {
    setState(() {
      _loading = true;
      _failed = false;
    });
    try {
      final timeline = await widget.load();
      if (!mounted) return;
      setState(() {
        _timeline = timeline;
        _loading = false;
      });
    } on Object {
      if (!mounted) return;
      setState(() {
        _failed = true;
        _loading = false;
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    final muted = context.pai.muted;
    final timeline = _timeline;
    final Widget body;
    if (_loading) {
      body = Text('Loading steps…', style: TextStyle(color: muted));
    } else if (_failed || timeline == null) {
      body = Row(
        children: [
          Expanded(
            child: Text('Could not load the steps.', style: TextStyle(color: muted)),
          ),
          TextButton(key: const Key('timeline-retry'), onPressed: _fetch, child: const Text('Retry')),
        ],
      );
    } else if (timeline.stages.every((stage) => stage.steps.isEmpty)) {
      body = Text(
        'No steps recorded.',
        key: const Key('timeline-empty'),
        style: TextStyle(color: muted),
      );
    } else {
      body = Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          for (final stage in timeline.stages) ...[
            if (timeline.stages.length > 1)
              Padding(
                padding: const EdgeInsets.only(top: PaiSpacing.sm, bottom: 2),
                child: Text(stage.title, style: Theme.of(context).textTheme.labelLarge),
              ),
            for (final step in stage.steps)
              _StepRow(step: step, deviceName: widget.deviceName, onOpen: widget.onOpenTask),
          ],
        ],
      );
    }
    return HudPanel(
      key: const Key('request-timeline'),
      title: 'Steps',
      padding: const EdgeInsets.all(PaiSpacing.md),
      child: body,
    );
  }
}

class _StepRow extends StatelessWidget {
  const _StepRow({required this.step, this.deviceName, this.onOpen});

  final TimelineStep step;
  final String? Function(String? id)? deviceName;
  final ValueChanged<String>? onOpen;

  @override
  Widget build(BuildContext context) {
    final muted = context.pai.muted;
    final device = step.deviceId == null ? null : (deviceName?.call(step.deviceId) ?? step.deviceId);
    final taskId = step.taskId;
    return ListTile(
      dense: true,
      contentPadding: EdgeInsets.zero,
      title: Text(step.name.isEmpty ? step.id : step.name, maxLines: 2, overflow: TextOverflow.ellipsis),
      subtitle: device == null ? null : Text('on $device', style: TextStyle(color: muted)),
      trailing: StatusChip(status: hudStatusForStep(step.state), label: step.state.label, compact: true),
      onTap: taskId == null || onOpen == null ? null : () => onOpen!(taskId),
    );
  }
}
