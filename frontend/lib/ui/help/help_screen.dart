import 'package:flutter/material.dart';

import '../../help/help_content.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';

part 'help_quiet.dart';

/// "What you can ask PAI": the in-app twin of the web Help page. Static, works offline.
class HelpScreen extends StatelessWidget {
  const HelpScreen({super.key});

  static Future<void> open(BuildContext context) =>
      Navigator.of(context).push<void>(MaterialPageRoute<void>(builder: (_) => const HelpScreen()));

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return const _QuietHelp();
    final text = Theme.of(context).textTheme;
    final muted = TextStyle(color: context.pai.muted);
    return Scaffold(
      appBar: AppBar(title: const Text('Help')),
      body: ListView(
        padding: const EdgeInsets.all(PaiSpacing.lg),
        children: [
          Text('What you can ask PAI', style: text.headlineSmall),
          const SizedBox(height: PaiSpacing.sm),
          Text(kHelpIntro, style: muted),
          const SizedBox(height: PaiSpacing.lg),
          for (final t in kHelpTopics) _TopicCard(topic: t),
          const SizedBox(height: PaiSpacing.sm),
          Text('How to talk to an agent', style: text.titleMedium),
          const SizedBox(height: PaiSpacing.sm),
          HudPanel(
            brackets: false,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                for (final (label, example) in kAgentHelp)
                  Padding(
                    padding: const EdgeInsets.only(bottom: PaiSpacing.sm),
                    child: Text.rich(
                      TextSpan(
                        children: [
                          TextSpan(
                            text: '$label: ',
                            style: const TextStyle(fontWeight: FontWeight.bold),
                          ),
                          TextSpan(text: example),
                        ],
                      ),
                    ),
                  ),
                Text(kAgentBudgetNote, style: muted),
              ],
            ),
          ),
          const SizedBox(height: PaiSpacing.lg),
          Text('Good to know', style: text.titleMedium),
          const SizedBox(height: PaiSpacing.sm),
          HudPanel(
            brackets: false,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                for (final n in kHelpGoodToKnow)
                  Padding(
                    padding: const EdgeInsets.only(bottom: PaiSpacing.sm),
                    child: Row(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        const Text('•  '),
                        Expanded(child: Text(n)),
                      ],
                    ),
                  ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _TopicCard extends StatelessWidget {
  const _TopicCard({required this.topic});
  final HelpTopic topic;

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    final scheme = Theme.of(context).colorScheme;
    return Padding(
      padding: const EdgeInsets.only(bottom: PaiSpacing.md),
      child: HudPanel(
        key: ValueKey('help-${topic.title}'),
        brackets: false,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(topic.title, style: text.titleMedium),
            const SizedBox(height: 2),
            Text(topic.needs, style: TextStyle(color: context.pai.muted, fontSize: 12)),
            const SizedBox(height: PaiSpacing.sm),
            for (final c in topic.can)
              Padding(
                padding: const EdgeInsets.only(bottom: 2),
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    const Text('•  '),
                    Expanded(child: Text(c)),
                  ],
                ),
              ),
            const SizedBox(height: PaiSpacing.sm),
            Text(
              '"${topic.say}"',
              style: TextStyle(color: scheme.primary, fontStyle: FontStyle.italic),
            ),
          ],
        ),
      ),
    );
  }
}
