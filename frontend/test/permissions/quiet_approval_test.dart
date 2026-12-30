import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/plugins/permissions/permission_models.dart';
import 'package:pai_mobile/ui/plugins/permissions/approval_words.dart';
import 'package:pai_mobile/ui/plugins/permissions/confirmation_dialog.dart';
import 'package:pai_mobile/ui/plugins/permissions/quiet_approval_card.dart';

import '../ui/golden_harness.dart';

/// The approval in the quiet look (boards Approval and PhoneApproval): a dialog on wide screens, a bottom sheet on
/// phones, the question in words, the command in a box, the warning when text came from outside, the scopes the
/// server allows, Deny focused first.
void main() {
  setUpAll(loadPaiFonts);

  const shell = ConfirmationRequest(
    capability: 'shell.exec',
    deviceName: 'Desk Linux',
    risk: ConfirmationRisk.high,
    parametersSummary: [ParamSummary(name: 'command', valuePreview: 'rm -rf /data/pai/backups/2026-10-*')],
    allowedScopes: [ConfirmationScope.once, ConfirmationScope.session],
    requiredBindingKeys: ['command'],
    untrustedInputs: ['command'],
  );

  Future<(List<ConfirmationDecision>, List<int>)> open(
    WidgetTester t,
    Size size,
    ConfirmationRequest r, {
    AppLook look = AppLook.quiet,
  }) async {
    final decisions = <ConfirmationDecision>[];
    final denied = <int>[];
    await pumpHud(
      t,
      Builder(
        builder: (ctx) => Scaffold(
          body: Center(
            child: TextButton(
              key: const Key('open'),
              onPressed: () => showConfirmationDialog(
                ctx,
                request: r,
                onConfirm: (d) async => decisions.add(d),
                onDeny: () async => denied.add(1),
              ),
              child: const Text('open'),
            ),
          ),
        ),
      ),
      size: size,
      mode: ThemeMode.light,
      look: look,
    );
    await t.tap(find.byKey(const Key('open')));
    for (var i = 0; i < 5; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    return (decisions, denied);
  }

  final guests = ConfirmationRequest.fromJson({
    'capability': 'google_calendar.update_event',
    'risk': 'high',
    'allowed_scopes': ['once'],
    'facts': [
      {'name': 'Account', 'value_preview': 'Google Calendar'},
      {'name': 'Event', 'value_preview': 'Standup, 2026-12-24T10:00:00'},
    ],
    'parameters_summary': [
      {'name': 'description', 'value_preview': 'Bring the numbers. ' * 30},
      {'name': 'eventId', 'value_preview': 'abc123'},
    ],
  });

  test('a connected service shows the account, what an id means and everything it gets', () {
    expect(approvalQuestion(guests), 'Google Calendar: update event?');
    expect(approvalSubject(guests), contains('Event: Standup, 2026-12-24T10:00:00'));
    expect(approvalSubject(guests), contains('Bring the numbers. ' * 30));
    expect(guests.withDeviceName('x').facts, hasLength(2));
    expect(guests.restrictedTo({}).facts, hasLength(2));
  });

  for (final look in AppLook.values) {
    testWidgets('the dialog shows them on a phone, ${look.name}', (t) async {
      await open(t, const Size(390, 844), guests, look: look);
      expect(find.textContaining('Standup', findRichText: true), findsWidgets);
      expect(find.textContaining('Bring the numbers. ' * 30, findRichText: true), findsWidgets);
      expect(t.takeException(), isNull);
    });
  }

  testWidgets('the card in the chat shows them too', (t) async {
    await pumpHud(
      t,
      Scaffold(
        body: SingleChildScrollView(
          child: QuietApprovalCard(request: guests, onApproveOnce: () async {}, onDeny: () async {}, onMore: () {}),
        ),
      ),
      size: const Size(390, 844),
      look: AppLook.quiet,
    );
    expect(find.textContaining('Standup'), findsOneWidget);
    expect(find.textContaining('Bring the numbers. ' * 30), findsOneWidget);
    expect(find.byKey(const Key('chat-approve-once')), findsOneWidget);
  });

  test('the question, subject and risk come from the request in words', () {
    expect(approvalQuestion(shell), 'Run a shell command on Desk Linux?');
    expect(approvalSubject(shell), 'rm -rf /data/pai/backups/2026-10-*');
    const inFolder = ConfirmationRequest(
      capability: 'shell.exec',
      parametersSummary: [
        ParamSummary(name: 'command', valuePreview: 'rm -rf build'),
        ParamSummary(name: 'cwd', valuePreview: '/home/u/app'),
      ],
    );
    expect(approvalSubject(inFolder), 'rm -rf build\n\nin /home/u/app');
    expect(riskLabel(ConfirmationRisk.high), 'High risk');
    expect(
      approvalQuestion(const ConfirmationRequest(capability: 'weather.lookup')),
      'Run weather.lookup?',
      reason: 'an unknown capability is named as it is',
    );
    expect(
      ConfirmationRequest.fromJson({
        'capability': 'x',
        'untrusted_inputs': ['path'],
      }).untrustedInputs,
      ['path'],
    );
  });

  testWidgets('desktop: a dialog with the warning and the allowed scopes; the chosen scope is sent', (t) async {
    final (decisions, _) = await open(t, const Size(1280, 800), shell);
    expect(find.byType(Dialog), findsOneWidget);
    expect(find.text('Run a shell command on Desk Linux?'), findsOneWidget);
    expect(find.byKey(const Key('confirm-untrusted')), findsOneWidget);
    expect(find.text('For this session, this exact command'), findsOneWidget);
    expect(find.text('Risky steps can only be approved here, never by voice.'), findsOneWidget);
    final deny = t.widget<InkWell>(find.byKey(const Key('confirm-deny')));
    expect(deny.autofocus, isTrue, reason: 'Deny holds the initial focus');
    await t.tap(find.byKey(const Key('scope-session')));
    await t.pump();
    await t.tap(find.byKey(const Key('confirm-allow')));
    await t.pumpAndSettle();
    expect(decisions.single.scope, ConfirmationScope.session);
    expect(find.byType(Dialog), findsNothing);
  });

  testWidgets('phone: a bottom sheet with segments; Deny sends a denial', (t) async {
    final (decisions, denied) = await open(t, const Size(390, 844), shell);
    expect(find.byType(BottomSheet), findsOneWidget);
    expect(find.text('Just this once'), findsOneWidget);
    expect(find.text('For this session'), findsOneWidget);
    await t.tap(find.byKey(const Key('confirm-deny')));
    await t.pumpAndSettle();
    expect(denied, [1]);
    expect(decisions, isEmpty);
    expect(t.takeException(), isNull);
  });

  testWidgets('a once-only request offers no scope choice and approves once', (t) async {
    final (decisions, _) = await open(
      t,
      const Size(1280, 800),
      const ConfirmationRequest(capability: 'files.delete', deviceName: 'Desk Linux', reason: 'Removes 4 files.'),
    );
    expect(find.text('Delete files on Desk Linux?'), findsOneWidget);
    expect(find.byKey(const Key('scope-once')), findsNothing);
    await t.tap(find.byKey(const Key('confirm-allow')));
    await t.pumpAndSettle();
    expect(decisions.single.scope, ConfirmationScope.once);
  });
}
