import 'package:flutter/material.dart';

import '../theme/theme.dart';
import '../widgets/pai/pai.dart';

/// The quiet look's start-up screen (PAI-FE-011): the PAI mark, the word "PAI" and what the app is doing, with a
/// small spinner, on the flat window background. The HUD look keeps its orb screen.
class QuietBootScreen extends StatelessWidget {
  const QuietBootScreen({super.key, required this.message});

  /// A short sentence, e.g. "Connecting to your PAI server…".
  final String message;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return Scaffold(
      backgroundColor: d.base,
      body: Center(
        child: Semantics(
          liveRegion: true,
          label: message,
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Container(
                key: const Key('boot-mark'),
                width: 56,
                height: 56,
                alignment: Alignment.center,
                decoration: BoxDecoration(color: d.accent, borderRadius: BorderRadius.circular(16)),
                child: PaiIcon(PaiGlyphs.brand, size: 32, color: d.onAccent, strokeWidth: 2.2),
              ),
              const SizedBox(height: 14),
              Text(
                'PAI',
                style: TextStyle(fontSize: 22, fontWeight: FontWeight.w700, letterSpacing: -0.4, color: p.strong),
              ),
              const SizedBox(height: 22),
              Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  SizedBox(width: 14, height: 14, child: CircularProgressIndicator(strokeWidth: 2, color: p.muted)),
                  const SizedBox(width: 10),
                  Text(
                    message,
                    key: const Key('boot-message'),
                    style: TextStyle(fontSize: 14, color: p.muted),
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }
}
