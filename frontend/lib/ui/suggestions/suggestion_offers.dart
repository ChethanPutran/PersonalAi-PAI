import 'dart:async';

import 'package:flutter/material.dart';

import '../../suggestions/suggestion_api.dart';
import '../theme/theme.dart';

/// The offers that wait for an answer, above the chat box (PAI-AGT-008): what happened, what would be asked, and
/// "Do it" / "Not now". Takes no room when there is nothing to offer. Drawn from the look's own surfaces.
class SuggestionOffers extends StatefulWidget {
  const SuggestionOffers({super.key, required this.api, required this.onAccept, this.reload});

  final SuggestionApi api;

  /// Sends the offer as a message; false when the chat cannot take it now, and the card stays.
  final bool Function(Suggestion offer) onAccept;

  /// The list is read again when this changes, and when the app comes back to the front.
  final Listenable? reload;

  @override
  State<SuggestionOffers> createState() => _SuggestionOffersState();
}

class _SuggestionOffersState extends State<SuggestionOffers> {
  List<Suggestion> _offers = const [];
  late final AppLifecycleListener _lifecycle = AppLifecycleListener(onResume: () => unawaited(_load()));

  @override
  void initState() {
    super.initState();
    _lifecycle;
    widget.reload?.addListener(_reload);
    unawaited(_load());
  }

  @override
  void dispose() {
    widget.reload?.removeListener(_reload);
    _lifecycle.dispose();
    super.dispose();
  }

  void _reload() => unawaited(_load());

  Future<void> _load() async {
    final offers = await widget.api.offers();
    if (mounted) setState(() => _offers = offers);
  }

  void _drop(Suggestion offer) => setState(
    () => _offers = [
      for (final o in _offers)
        if (o.id != offer.id) o,
    ],
  );

  Future<void> _dismiss(Suggestion offer) async {
    try {
      await widget.api.dismiss(offer.id);
    } catch (e) {
      if (mounted) ScaffoldMessenger.maybeOf(context)?.showSnackBar(SnackBar(content: Text("Couldn't save that: $e")));
      return;
    }
    if (mounted) _drop(offer);
  }

  @override
  Widget build(BuildContext context) {
    if (_offers.isEmpty) return const SizedBox.shrink();
    final d = context.design;
    final p = context.pai;
    return ConstrainedBox(
      constraints: BoxConstraints(maxHeight: MediaQuery.sizeOf(context).height * 0.3),
      child: ListView(
        shrinkWrap: true,
        padding: const EdgeInsets.fromLTRB(12, 4, 12, 4),
        children: [
          for (final offer in _offers)
            Container(
              key: Key('offer-${offer.id}'),
              margin: const EdgeInsets.only(bottom: 6),
              padding: const EdgeInsets.fromLTRB(12, 10, 12, 4),
              decoration: BoxDecoration(
                color: d.raised,
                borderRadius: BorderRadius.circular(10),
                border: Border.all(color: d.accentText.withValues(alpha: 0.35)),
              ),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(offer.title, style: const TextStyle(fontSize: 14, fontWeight: FontWeight.w600)),
                  const SizedBox(height: 2),
                  Text(offer.requestText, style: TextStyle(fontSize: 13, color: p.muted)),
                  Wrap(
                    spacing: 8,
                    children: [
                      TextButton(
                        onPressed: () {
                          if (widget.onAccept(offer)) _drop(offer);
                        },
                        child: const Text('Do it'),
                      ),
                      TextButton(
                        onPressed: () => unawaited(_dismiss(offer)),
                        child: Text('Not now', style: TextStyle(color: p.muted)),
                      ),
                    ],
                  ),
                ],
              ),
            ),
        ],
      ),
    );
  }
}
