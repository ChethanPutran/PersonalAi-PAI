import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/overlay/overlay_controller.dart';
import 'package:pai_mobile/plugins/permissions/permission_models.dart';
import 'package:pai_mobile/ui/plugins/permissions/confirmation_dialog.dart';
import 'package:pai_mobile/ui/plugins/permissions/quiet_approval_card.dart';

import '../ui/golden_harness.dart';

/// One question for everything a script reads (PAI-ORCH-045, 4.1): all its places in one dialog, allow all, choose
/// some, or no. In both looks, on a phone and on a wide screen.
void main() {
  setUpAll(loadPaiFonts);

  final request = ConfirmationRequest.fromJson({
    'capability': 'files.list',
    'device_id': 's1',
    'risk': 'low',
    'allowed_scopes': ['once'],
    'reason': 'Lists a folder.',
    'parameters_summary': [
      {'name': 'path', 'value_preview': '/data/pai/logs'},
    ],
    'places': [
      {'id': '1', 'device_id': 's1', 'device_name': 'Cloud', 'text': '/data/pai/logs'},
      {'id': '2', 'device_id': 's1', 'device_name': 'Cloud', 'text': 'logs of containers'},
      {'id': '3', 'device_id': 'l1', 'device_name': 'Laptop', 'text': '/home/amy/Documents'},
    ],
  });

  Future<(List<ConfirmationDecision>, List<int>)> open(WidgetTester t, AppLook look, Size size) async {
    final decisions = <ConfirmationDecision>[];
    final denied = <int>[];
    await pumpHud(
      t,
      Builder(
        builder: (ctx) => Scaffold(
          body: TextButton(
            key: const Key('open'),
            onPressed: () => showConfirmationDialog(
              ctx,
              request: request,
              onConfirm: (d) async => decisions.add(d),
              onDeny: () async => denied.add(1),
            ),
            child: const Text('open'),
          ),
        ),
      ),
      size: size,
      look: look,
    );
    await t.tap(find.byKey(const Key('open')));
    for (var i = 0; i < 5; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    return (decisions, denied);
  }

  Future<void> tapKey(WidgetTester t, String key) async {
    await t.ensureVisible(find.byKey(Key(key)));
    await t.pump();
    await t.tap(find.byKey(Key(key)));
    await t.pump(const Duration(milliseconds: 300));
  }

  for (final look in AppLook.values) {
    for (final (name, size) in [('phone', phone), ('wide', const Size(1100, 800))]) {
      group('$look on $name:', () {
        testWidgets('shows every place by device, and nothing about the one step that asks', (t) async {
          await open(t, look, size);
          expect(find.text('PAI wants to read'), findsOneWidget);
          for (final text in ['Cloud', '/data/pai/logs', 'logs of containers', 'Laptop', '/home/amy/Documents']) {
            expect(find.text(text), findsOneWidget, reason: text);
          }
          expect(find.textContaining('Lists a folder'), findsNothing);
          expect(find.byKey(const Key('scope-once')), findsNothing);
          expect(t.takeException(), isNull);
        });

        testWidgets('Allow names all of them', (t) async {
          final (decisions, _) = await open(t, look, size);
          await tapKey(t, 'confirm-allow');
          expect(decisions.single.toBody(), {
            'scope': 'once',
            'places': ['1', '2', '3'],
          });
        });

        testWidgets('Choose allows some, and never none', (t) async {
          final (decisions, _) = await open(t, look, size);
          await tapKey(t, 'read-choose');
          await tapKey(t, 'place-2');
          await tapKey(t, 'place-3');
          await tapKey(t, 'place-1');
          await tapKey(t, 'confirm-allow');
          expect(decisions, isEmpty, reason: 'with nothing ticked the button does nothing');
          await tapKey(t, 'place-1');
          await tapKey(t, 'confirm-allow');
          expect(decisions.single.places, ['1']);
        });

        testWidgets('No declines', (t) async {
          final (decisions, denied) = await open(t, look, size);
          expect(find.text('No'), findsOneWidget);
          await tapKey(t, 'confirm-deny');
          expect((decisions.length, denied.length), (0, 1));
        });
      });
    }
  }

  testWidgets('the card in the chat shows the places, so its approval is for all of them', (t) async {
    ConfirmationDecision? sent;
    var more = 0;
    await pumpHud(
      t,
      Scaffold(
        body: QuietApprovalCard(
          request: request,
          onApproveOnce: () async => sent = request.approveOnce,
          onDeny: () async {},
          onMore: () => more++,
        ),
      ),
      look: AppLook.quiet,
    );
    expect(find.textContaining('Laptop: /home/amy/Documents'), findsOneWidget);
    await t.tap(find.text('Allow'));
    await t.pump();
    expect(sent!.places, ['1', '2', '3']);
    await t.tap(find.text('Choose…'));
    expect(more, 1);
  });

  test('a screen that does not show the places approves only the one step', () {
    expect(OverlayController.decisionFor(request, 'once', false).toBody(), {'scope': 'once'});
    expect(OverlayController.decisionFor(request, 'session', false).toBody(), {'scope': 'once'});
  });

  test('copies of a request keep its places; an ordinary one has none', () {
    expect(request.withDeviceName('x').places, hasLength(3));
    expect(request.restrictedTo({ConfirmationScope.once}).places, hasLength(3));
    const plain = ConfirmationRequest(capability: 'files.read');
    expect(plain.approveOnce, const ConfirmationDecision.once());
    expect(plain.approveOnce.toBody(), {'scope': 'once'});
  });
}
