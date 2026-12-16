import 'package:flutter/material.dart';

import '../../home/plugin_availability.dart';
import '../../home/prompt_template.dart';
import '../../home/saved_prompt.dart';
import '../../home/saved_prompts_controller.dart';
import '../../home/starter_goals.dart';
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';
import 'prompt_parameters_dialog.dart';

/// The quiet look's Saved prompts page (PAI-FE-011, boards SavedPrompts and PhoneSavedPrompts), opened from Home's
/// toolbar.
///
/// Desktop: a "‹ Home" back link over two columns, the user's saved prompts (blanks drawn as `{name}` chips, a
/// Delete button per row) beside "Try asking" (ready suggestions, then the ones that need a plugin turned on).
/// Phone: a large title and one list, blanks written `[name]`; a row is deleted by swiping it left. Choosing a prompt
/// asks for its blanks first ([showPromptParametersDialog]) and hands the finished text to [onUse]; nothing is sent.
class SavedPromptsPage extends StatelessWidget {
  /// Creates the page.
  const SavedPromptsPage({
    super.key,
    required this.controller,
    required this.onUse,
    this.availability,
    this.onOpenCapabilities,
    this.goals = kStarterGoals,
  });

  /// Where the prompts come from.
  final SavedPromptsController controller;

  /// Puts a request into Home's input (and the caller closes the page).
  final ValueChanged<String> onUse;

  /// What plugins the user has; without it there is no "Try asking" column.
  final PluginAvailability? availability;

  /// Opens Capabilities (a locked suggestion).
  final VoidCallback? onOpenCapabilities;

  /// The suggestions to choose from.
  final List<StarterGoal> goals;

  /// Tile colours of the saved rows, in turn (the board's blue, orange, green, grey).
  static const _tileColors = [PaiTileColors.blue, PaiTileColors.orange, PaiTileColors.green, PaiTileColors.grey];

  Future<void> _open(BuildContext context, SavedPrompt prompt) async {
    var text = prompt.text;
    final template = PromptTemplate.parse(prompt.text);
    if (template.hasPlaceholders) {
      final filled = await showPromptParametersDialog(context, template);
      if (filled == null) return; // cancelled: nothing changes and the use is not recorded
      text = filled;
    }
    onUse(text);
    controller.markUsed(prompt);
  }

  @override
  Widget build(BuildContext context) {
    final phone = paiIsPhone(context);
    final d = context.design;
    return Scaffold(
      key: const Key('saved-prompts-page'),
      backgroundColor: phone ? d.grouped : d.base,
      body: SafeArea(
        child: ListenableBuilder(
          listenable: controller,
          builder: (context, _) => phone ? _phone(context) : _desktop(context),
        ),
      ),
    );
  }

  Widget _back(BuildContext context, {required bool phone}) {
    final d = context.design;
    return Semantics(
      button: true,
      label: 'Back to Home',
      excludeSemantics: true,
      child: InkWell(
        key: const Key('saved-prompts-back'),
        borderRadius: BorderRadius.circular(8),
        onTap: () => Navigator.of(context).maybePop(),
        child: SizedBox(
          height: phone ? 44 : 30,
          child: Padding(
            padding: EdgeInsets.symmetric(horizontal: phone ? 0 : 8),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                PaiIcon(
                  PaiGlyphs.chevronLeft,
                  size: phone ? 22 : 16,
                  color: d.accentText,
                  strokeWidth: phone ? 2.2 : 1.75,
                ),
                const SizedBox(width: 2),
                Text(
                  'Home',
                  style: TextStyle(fontSize: phone ? 16 : 13, fontWeight: FontWeight.w500, color: d.accentText),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  /// The error line, or null when the prompts loaded.
  Widget? _error(BuildContext context) {
    final error = controller.error;
    if (error == null) return null;
    return Text(
      error,
      key: const Key('saved-prompts-error'),
      style: TextStyle(color: context.pai.red),
    );
  }

  Widget _desktop(BuildContext context) {
    final p = context.pai;
    final prompts = controller.prompts;
    final left = Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          'Saved prompts',
          style: TextStyle(fontSize: 26, fontWeight: FontWeight.w700, letterSpacing: -0.65, color: p.strong),
        ),
        const SizedBox(height: 4),
        Text(
          'Requests you kept with the bookmark. Words in braces are blanks you fill in each time.',
          style: TextStyle(fontSize: 14, height: 1.4, color: p.muted),
        ),
        const SizedBox(height: 16),
        if (_error(context) case final error?) ...[error, const SizedBox(height: 10)],
        if (prompts.isNotEmpty) ...[
          PaiGroup(
            children: [
              for (var i = 0; i < prompts.length; i++)
                _DesktopRow(
                  prompt: prompts[i],
                  color: _tileColors[i % _tileColors.length],
                  onOpen: () => _open(context, prompts[i]),
                  onDelete: () => controller.delete(prompts[i]),
                ),
            ],
          ),
          const SizedBox(height: 10),
        ],
        Padding(
          padding: const EdgeInsets.symmetric(horizontal: 4),
          child: Text(
            'Nothing saved yet? Type a request on Home and tap the bookmark to keep it.',
            key: const Key('saved-prompts-empty'),
            style: TextStyle(fontSize: 12.5, color: p.muted),
          ),
        ),
      ],
    );
    final right = availability == null
        ? null
        : _TryAsking(
            availability: availability!,
            goals: goals,
            onUse: onUse,
            onOpenCapabilities: onOpenCapabilities ?? () {},
          );
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        PaiPageHeader(title: 'Prompts', leading: _back(context, phone: false)),
        Expanded(
          child: LayoutBuilder(
            builder: (context, box) {
              final twoColumns = right != null && box.maxWidth >= 880;
              return SingleChildScrollView(
                padding: const EdgeInsets.symmetric(horizontal: 40, vertical: 32),
                child: Center(
                  child: ConstrainedBox(
                    constraints: const BoxConstraints(maxWidth: 920),
                    child: twoColumns
                        ? Row(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Expanded(flex: 12, child: left),
                              const SizedBox(width: 28),
                              Expanded(
                                flex: 10,
                                child: Padding(padding: const EdgeInsets.only(top: 4), child: right),
                              ),
                            ],
                          )
                        : Column(
                            crossAxisAlignment: CrossAxisAlignment.stretch,
                            children: [
                              left,
                              if (right != null) ...[const SizedBox(height: 28), right],
                            ],
                          ),
                  ),
                ),
              );
            },
          ),
        ),
      ],
    );
  }

  Widget _phone(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final prompts = controller.prompts;
    return ListView(
      padding: const EdgeInsets.fromLTRB(20, 8, 20, 24),
      children: [
        Align(alignment: Alignment.centerLeft, child: _back(context, phone: true)),
        const SizedBox(height: 8),
        const PaiLargeTitle('Saved prompts'),
        const SizedBox(height: 18),
        if (_error(context) case final error?) ...[error, const SizedBox(height: 12)],
        if (prompts.isNotEmpty) ...[
          PaiGroup(
            background: d.raised,
            dividerIndent: 16,
            children: [
              for (final prompt in prompts)
                Dismissible(
                  key: Key('saved-swipe-${prompt.id}'),
                  direction: DismissDirection.endToStart,
                  background: Container(
                    color: p.red,
                    alignment: Alignment.centerRight,
                    padding: const EdgeInsets.only(right: 20),
                    child: const Text(
                      'Delete',
                      style: TextStyle(color: Colors.white, fontSize: 15, fontWeight: FontWeight.w600),
                    ),
                  ),
                  confirmDismiss: (_) => controller.delete(prompt),
                  child: _PhoneRow(prompt: prompt, onOpen: () => _open(context, prompt)),
                ),
            ],
          ),
          const SizedBox(height: 8),
        ],
        Padding(
          padding: const EdgeInsets.symmetric(horizontal: 16),
          child: Text(
            prompts.isEmpty
                ? 'Nothing saved yet. Type a request on Home and tap the bookmark to keep it.'
                : 'Type a request and tap the bookmark to keep it.',
            key: const Key('saved-prompts-empty'),
            style: TextStyle(fontSize: 13, height: 1.45, color: p.muted),
          ),
        ),
      ],
    );
  }
}

class _DesktopRow extends StatelessWidget {
  const _DesktopRow({required this.prompt, required this.color, required this.onOpen, required this.onDelete});

  final SavedPrompt prompt;
  final Color color;
  final VoidCallback onOpen;
  final VoidCallback onDelete;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    return Material(
      color: Colors.transparent,
      child: InkWell(
        key: Key('saved-${prompt.id}'),
        onTap: onOpen,
        hoverColor: d.field,
        child: Padding(
          padding: const EdgeInsets.fromLTRB(14, 10, 10, 10),
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Padding(
                padding: const EdgeInsets.only(top: 1),
                child: PaiTile(PaiGlyphs.bookmark, color: color),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: Padding(
                  padding: const EdgeInsets.only(top: 3),
                  child: PromptTemplateText(PromptTemplate.parse(prompt.text)),
                ),
              ),
              const SizedBox(width: 8),
              TextButton(
                key: Key('saved-delete-${prompt.id}'),
                onPressed: onDelete,
                style: TextButton.styleFrom(
                  foregroundColor: context.pai.muted,
                  minimumSize: const Size(0, 28),
                  padding: const EdgeInsets.symmetric(horizontal: 10),
                  tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(7)),
                  textStyle: Theme.of(
                    context,
                  ).textTheme.labelLarge?.copyWith(fontSize: 12.5, fontWeight: FontWeight.w500),
                ),
                child: const Text('Delete'),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _PhoneRow extends StatelessWidget {
  const _PhoneRow({required this.prompt, required this.onOpen});

  final SavedPrompt prompt;
  final VoidCallback onOpen;

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    final text = PromptTemplate.parse(prompt.text).segments.map((s) => s.blank ? '[${s.text}]' : s.text).join();
    return Material(
      color: context.design.raised,
      child: InkWell(
        key: Key('saved-${prompt.id}'),
        onTap: onOpen,
        child: ConstrainedBox(
          constraints: const BoxConstraints(minHeight: 56),
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
            child: Row(
              children: [
                const PaiTile(PaiGlyphs.bookmark, color: PaiTileColors.blue, size: 30),
                const SizedBox(width: 12),
                Expanded(
                  child: Text(text, style: TextStyle(fontSize: 15, height: 1.35, color: p.strong)),
                ),
                const SizedBox(width: 12),
                PaiIcon(PaiGlyphs.chevronRight, size: 14, color: p.faint),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

/// "Try asking" beside the saved prompts: ready suggestions (arrow, tap = use) then locked ones (lock, what they
/// need, tap = Capabilities).
class _TryAsking extends StatelessWidget {
  const _TryAsking({
    required this.availability,
    required this.goals,
    required this.onUse,
    required this.onOpenCapabilities,
  });

  final PluginAvailability availability;
  final List<StarterGoal> goals;
  final ValueChanged<String> onUse;
  final VoidCallback onOpenCapabilities;

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: availability.changes,
      builder: (context, _) {
        final split = splitStarters(goals, availability.isAvailable);
        final ready = split.ready.take(3).toList();
        final locked = split.locked.take(2).toList();
        if (ready.isEmpty && locked.isEmpty) return const SizedBox.shrink();
        final d = context.design;
        final p = context.pai;
        Widget row({
          required Key key,
          required PaiGlyph glyph,
          required Color iconColor,
          required Widget body,
          required VoidCallback onTap,
        }) => Material(
          color: Colors.transparent,
          child: InkWell(
            key: key,
            onTap: onTap,
            hoverColor: d.field,
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 11),
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Padding(
                    padding: const EdgeInsets.only(top: 1),
                    child: PaiIcon(glyph, size: 18, color: iconColor),
                  ),
                  const SizedBox(width: 12),
                  Expanded(child: body),
                ],
              ),
            ),
          ),
        );
        return Column(
          key: const Key('starter-gallery'),
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              'Try asking',
              style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
            ),
            const SizedBox(height: 10),
            PaiGroup(
              dividerIndent: 44,
              children: [
                for (final goal in ready)
                  row(
                    key: Key('starter-ready-${goal.text}'),
                    glyph: PaiGlyphs.arrowUpRight,
                    iconColor: d.accentText,
                    body: Text(goal.text, style: TextStyle(fontSize: 13.5, color: p.strong)),
                    onTap: () => onUse(goal.text),
                  ),
                for (final (goal, missing) in locked)
                  row(
                    key: Key('starter-locked-${goal.text}'),
                    glyph: PaiGlyphs.lock,
                    iconColor: p.faint,
                    body: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(goal.text, style: TextStyle(fontSize: 13.5, color: p.muted)),
                        const SizedBox(height: 2),
                        Text(
                          'Needs ${missing.join(' and ')}. Turn it on in Capabilities.',
                          style: TextStyle(fontSize: 12, color: p.muted),
                        ),
                      ],
                    ),
                    onTap: onOpenCapabilities,
                  ),
              ],
            ),
          ],
        );
      },
    );
  }
}
