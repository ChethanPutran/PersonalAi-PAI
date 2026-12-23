import 'dart:async';

import 'package:flutter/material.dart';

import '../../integrations/integration.dart';
import '../../integrations/integrations_api.dart';
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';
import 'integrations_screen.dart';

/// Under a reply: a button for each service the request named that PAI cannot use yet. It opens Integrations; when the
/// user comes back, [onConnected] gets the ids of the offered services that work now.
class ConnectOffers extends StatelessWidget {
  const ConnectOffers({super.key, required this.offers, required this.api, required this.onConnected});
  final List<ConnectOffer> offers;
  final IntegrationsApi api;
  final void Function(Set<String> ids) onConnected;

  Future<void> _open(BuildContext context) async {
    await Navigator.of(context).push<void>(MaterialPageRoute(builder: (_) => IntegrationsScreen(api: api)));
    try {
      final working = {
        for (final s in (await api.list()).services)
          if (s.connection case final link? when !link.needsReconnect) s.id,
      };
      onConnected(working);
    } catch (_) {
      // the buttons stay; the Integrations screen has already said what is wrong
    }
  }

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(top: PaiSpacing.sm),
    child: Wrap(
      spacing: PaiSpacing.sm,
      runSpacing: PaiSpacing.sm,
      children: [
        for (final offer in offers)
          PaiPillButton(
            key: Key('connect-offer-${offer.id}'),
            label: offer.reconnect ? 'Connect ${offer.name} again' : 'Connect ${offer.name}',
            onPressed: () => unawaited(_open(context)),
          ),
      ],
    ),
  );
}
