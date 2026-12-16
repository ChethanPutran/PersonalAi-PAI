import 'package:flutter/material.dart';

import '../../tasks/request_timeline.dart';
import '../../tasks/task.dart';
import '../../tasks/task_event_stream.dart';
import '../../tasks/task_service.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import 'request_timeline_view.dart';
import 'requests_quiet.dart';

/// Activity, "Requests": what the user asked PAI, newest first. A request opens to its steps.
class RequestsScreen extends StatefulWidget {
  /// Creates the screen.
  const RequestsScreen({
    super.key,
    required this.service,
    this.deviceName,
    this.initialRequestId,
    this.live,
    this.onOpenTask,
  });

  /// Where the requests and their steps come from.
  final TaskService service;

  /// A device's display name by id, for the steps.
  final String? Function(String? id)? deviceName;

  /// The request to show first (opened from a task).
  final String? initialRequestId;

  /// The live task feed (the quiet look updates the steps from it).
  final TaskLiveFeed? live;

  /// Opens a step's task (the quiet look).
  final void Function(Task task)? onOpenTask;

  @override
  State<RequestsScreen> createState() => _RequestsScreenState();
}

class _RequestsScreenState extends State<RequestsScreen> {
  List<RequestSummary>? _requests;
  bool _failed = false;

  bool _started = false;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    // The quiet look's screen loads its own list; only the HUD list is loaded here.
    if (_started) return;
    _started = true;
    if (context.design.brackets) _load();
  }

  Future<void> _load() async {
    setState(() => _failed = false);
    try {
      final requests = await widget.service.getRecentRequests();
      if (mounted) setState(() => _requests = requests);
    } on Object {
      if (mounted) setState(() => _failed = true);
    }
  }

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) {
      return Scaffold(
        body: QuietRequests(
          service: widget.service,
          deviceName: widget.deviceName,
          initialRequestId: widget.initialRequestId,
          live: widget.live,
          onOpenTask: widget.onOpenTask,
          onBack: Navigator.of(context).canPop() ? () => Navigator.of(context).maybePop() : null,
        ),
      );
    }
    final muted = context.pai.muted;
    final requests = _requests;
    final Widget body;
    if (_failed && requests == null) {
      body = HudErrorState(
        title: 'Failed to load requests',
        message: 'The list of your requests could not be retrieved from the server.',
        onRetry: _load,
      );
    } else if (requests == null) {
      body = const HudSkeletonList();
    } else if (requests.isEmpty) {
      body = const HudEmptyState(
        icon: Icons.history,
        title: 'No requests yet',
        message: 'What you ask PAI to do will be listed here.',
      );
    } else {
      body = ListView.separated(
        padding: const EdgeInsets.all(PaiSpacing.lg),
        itemCount: requests.length,
        separatorBuilder: (_, _) => const SizedBox(height: PaiSpacing.md),
        itemBuilder: (context, index) {
          final request = requests[index];
          return HudPanel(
            key: Key('request-${request.requestId}'),
            brackets: false,
            onTap: () => Navigator.of(context).push(
              MaterialPageRoute<void>(
                builder: (_) => HudScaffold(
                  appBar: HudAppBar(title: 'Request'),
                  body: ListView(
                    padding: const EdgeInsets.all(PaiSpacing.lg),
                    children: [
                      Text(request.goal),
                      const SizedBox(height: PaiSpacing.md),
                      RequestTimelineView(
                        load: () => widget.service.getRequestTimeline(request.requestId),
                        deviceName: widget.deviceName,
                      ),
                    ],
                  ),
                ),
              ),
            ),
            child: Row(
              children: [
                Expanded(
                  child: Text(
                    request.goal.isEmpty ? 'Request' : request.goal,
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                  ),
                ),
                const SizedBox(width: PaiSpacing.md),
                Text(request.status, style: TextStyle(color: muted)),
              ],
            ),
          );
        },
      );
    }
    return HudScaffold(
      appBar: HudAppBar(
        title: 'Requests',
        actions: [
          HudIconButton(tooltip: 'Refresh', icon: Icons.refresh, onPressed: _load),
          const SizedBox(width: 8),
        ],
      ),
      body: body,
    );
  }
}
