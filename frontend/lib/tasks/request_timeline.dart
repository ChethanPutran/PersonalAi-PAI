import 'task.dart';

/// What happened to one step of a request's plan, as the server's timeline reports it.
///
/// An unknown wire value maps to [unknown] so a newer server never breaks the screen.
enum PlanStepState {
  pending('pending', 'Waiting'),
  running('running', 'Running'),
  completed('completed', 'Done'),
  failed('failed', 'Failed'),
  cancelled('cancelled', 'Cancelled'),
  interrupted('interrupted', 'Interrupted'),
  superseded('superseded', 'Replaced'),
  notRun('not_run', 'Not run'),
  unknown('unknown', 'Unknown');

  const PlanStepState(this.wire, this.label);

  /// The value in the timeline's `status`.
  final String wire;

  /// Plain-language name.
  final String label;

  /// Reads a wire value; unknown values are [unknown].
  static PlanStepState fromWire(String? value) {
    for (final state in values) {
      if (state.wire == value) return state;
    }
    return unknown;
  }
}

/// One step of a stage, joined with the task that ran it when the app has that task.
class TimelineStep {
  /// Creates a step.
  const TimelineStep({
    required this.id,
    required this.name,
    required this.capability,
    required this.state,
    this.deviceId,
    this.executorId,
    this.taskId,
  });

  /// The planner's step id (what `depends_on` refers to).
  final String id;

  /// The step's label from the plan.
  final String name;

  /// The capability it calls, or null.
  final String? capability;

  /// What happened to it.
  final PlanStepState state;

  /// The device and executor of the matching task, null while no task exists for the step.
  final String? deviceId;
  final String? executorId;

  /// The matching task, for opening it.
  final String? taskId;

  /// A copy joined with [task].
  TimelineStep withTask(Task task) => TimelineStep(
    id: id,
    name: name,
    capability: capability,
    state: state,
    deviceId: task.deviceId,
    executorId: task.executorId,
    taskId: task.id,
  );
}

/// One plan of the request: the first plan, a next stage, or a replacement after a failure.
class TimelineStage {
  /// Creates a stage.
  const TimelineStage({required this.stage, required this.title, required this.status, required this.steps});

  /// Reads a stage from the timeline JSON.
  factory TimelineStage.fromJson(Map<String, dynamic> json) => TimelineStage(
    stage: json['stage'] is int ? json['stage'] as int : 1,
    title: (json['title'] ?? 'Planned').toString(),
    status: (json['status'] ?? '').toString(),
    steps: [
      for (final raw in (json['steps'] as List? ?? const []))
        if (raw is Map)
          TimelineStep(
            id: (raw['id'] ?? '').toString(),
            name: (raw['name'] ?? raw['capability'] ?? '').toString(),
            capability: raw['capability']?.toString(),
            state: PlanStepState.fromWire(raw['status']?.toString()),
          ),
    ],
  );

  /// The planning stage number.
  final int stage;

  /// "Planned", "Planned the next stage" or "Re-planned after a failure".
  final String title;

  /// The plan's own status (created, executing, completed, ...).
  final String status;

  /// Its steps in plan order.
  final List<TimelineStep> steps;
}

/// One request as an ordered history of its plans and steps.
class RequestTimeline {
  /// Creates a timeline.
  const RequestTimeline({required this.requestId, required this.stages});

  /// Reads the `GET /plans/{id}/timeline` body. Anything that is not a map gives an empty timeline.
  factory RequestTimeline.fromJson(String requestId, Object? json) {
    final stages = json is Map
        ? [
            for (final raw in (json['stages'] as List? ?? const []))
              if (raw is Map) TimelineStage.fromJson(Map<String, dynamic>.from(raw)),
          ]
        : <TimelineStage>[];
    return RequestTimeline(requestId: requestId, stages: stages);
  }

  /// The request id (the server's goal id).
  final String requestId;

  /// Every plan of the request, oldest first.
  final List<TimelineStage> stages;

  /// Joins each step with the task that ran it, by `(stage, step id)`. A step with no task keeps no device: the
  /// timeline never guesses one.
  RequestTimeline joinTasks(Iterable<Task> tasks) {
    final byStep = <String, Task>{
      for (final task in tasks)
        if (task.requestId == requestId && task.stepId != null) '${task.stage}:${task.stepId}': task,
    };
    return RequestTimeline(
      requestId: requestId,
      stages: [
        for (final stage in stages)
          TimelineStage(
            stage: stage.stage,
            title: stage.title,
            status: stage.status,
            steps: [
              for (final step in stage.steps)
                if (byStep['${stage.stage}:${step.id}'] case final task?) step.withTask(task) else step,
            ],
          ),
      ],
    );
  }
}

/// One user request in the Activity list: what was asked and how far it got.
class RequestSummary {
  /// Creates a summary.
  const RequestSummary({required this.requestId, required this.goal, required this.status, this.createdAt});

  /// The request id (the plan's `goal_id`).
  final String requestId;

  /// The user's words, as the planner recorded them.
  final String goal;

  /// The newest plan's status (created, executing, completed, failed, ...), shown as the server states it.
  final String status;

  /// When the request's first plan was made.
  final DateTime? createdAt;

  /// Groups `GET /plans` rows (newest first) into one summary per request: the request's status is its newest plan's
  /// and its time is its oldest plan's. Rows without a request id are skipped.
  static List<RequestSummary> fromPlans(Object? body) {
    final rows = body is Map && body['plans'] is List ? body['plans'] as List : const [];
    final order = <String>[];
    final newest = <String, Map>{};
    final oldestAt = <String, DateTime?>{};
    final goals = <String, String>{};
    for (final raw in rows) {
      if (raw is! Map) continue;
      final id = raw['goal_id']?.toString() ?? '';
      if (id.isEmpty) continue;
      if (!newest.containsKey(id)) {
        order.add(id);
        newest[id] = raw;
      }
      oldestAt[id] = DateTime.tryParse(raw['created_at']?.toString() ?? '') ?? oldestAt[id];
      final goal = raw['goal']?.toString() ?? '';
      if (goal.isNotEmpty && (raw['kind'] == 'initial' || !goals.containsKey(id))) goals[id] = goal;
    }
    return [
      for (final id in order)
        RequestSummary(
          requestId: id,
          goal: goals[id] ?? '',
          status: newest[id]!['status']?.toString() ?? '',
          createdAt: oldestAt[id],
        ),
    ];
  }
}
