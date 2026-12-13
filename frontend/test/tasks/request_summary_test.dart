import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/tasks/request_timeline.dart';
import 'package:pai_mobile/ui/tasks/requests_screen.dart';
import 'package:pai_mobile/ui/widgets/hud/hud.dart';

import '../ui/golden_harness.dart';
import 'helpers.dart';

const _plans = {
  'plans': [
    // newest first, as the server returns them
    {
      'goal_id': 'r2',
      'kind': 'replan',
      'status': 'completed',
      'goal': 'fixed goal',
      'created_at': '2026-12-13T10:05:00Z',
    },
    {
      'goal_id': 'r2',
      'kind': 'initial',
      'status': 'superseded',
      'goal': 'open the logs',
      'created_at': '2026-12-13T10:00:00Z',
    },
    {
      'goal_id': 'r1',
      'kind': 'initial',
      'status': 'failed',
      'goal': 'take a photo',
      'created_at': '2026-12-13T09:00:00Z',
    },
    {'goal': 'no request id'},
  ],
};

class _Service extends CountingTaskService {
  _Service({this.fail = false, this.empty = false}) : super(const []);
  final bool fail;
  final bool empty;

  @override
  Future<List<RequestSummary>> getRecentRequests() async {
    if (fail) throw StateError('down');
    return empty ? const [] : RequestSummary.fromPlans(_plans);
  }

  @override
  Future<RequestTimeline> getRequestTimeline(String requestId) async => RequestTimeline.fromJson(requestId, {
    'stages': [
      {
        'stage': 1,
        'title': 'Planned',
        'status': 'completed',
        'steps': [
          {'id': 'task_1', 'name': 'Open logs', 'capability': 'files.read', 'status': 'completed'},
        ],
      },
    ],
  });
}

void main() {
  setUpAll(loadPaiFonts);

  test(
    'plans group into one request each: newest status, first goal, oldest time; rows without a request id are skipped',
    () {
      final list = RequestSummary.fromPlans(_plans);
      expect(list.map((r) => r.requestId), ['r2', 'r1']);
      expect(list.first.status, 'completed');
      expect(list.first.goal, 'open the logs', reason: 'the user-facing goal is the initial plan, not the replan');
      expect(list.first.createdAt, DateTime.parse('2026-12-13T10:00:00Z'));
      expect(RequestSummary.fromPlans('nonsense'), isEmpty);
    },
  );

  testWidgets('requests are listed, and one opens to its steps', (t) async {
    await pumpHud(t, RequestsScreen(service: _Service()));
    await t.pump();
    expect(find.text('open the logs'), findsOneWidget);
    expect(find.text('take a photo'), findsOneWidget);
    await t.tap(find.byKey(const Key('request-r2')));
    await t.pumpAndSettle();
    expect(find.text('Open logs'), findsOneWidget);
  });

  testWidgets('no requests says so', (t) async {
    await pumpHud(t, RequestsScreen(service: _Service(empty: true)));
    await t.pump();
    expect(find.byWidgetPredicate((w) => w is HudEmptyState && w.title == 'No requests yet'), findsOneWidget);
  });

  testWidgets('a failed load says so', (t) async {
    await pumpHud(t, RequestsScreen(service: _Service(fail: true)));
    await t.pump();
    expect(find.byWidgetPredicate((w) => w is HudErrorState && w.title == 'Failed to load requests'), findsOneWidget);
  });
}
