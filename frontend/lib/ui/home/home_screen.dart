import 'package:flutter/material.dart';

import '../../home/home_overview.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';
import '../../home/plugin_availability.dart';
import '../../home/saved_prompts_controller.dart';
import 'home_sections.dart';
import 'saved_prompts_section.dart';
import 'starter_gallery.dart';

/// Example requests shown under the input; tapping one fills the input, it is never sent by itself.
const List<String> kHomeExamples = [
  'Build me a website.',
  'Control my phone.',
  'Run code on my server.',
  'Find something in my files.',
  'Research a topic and prepare a report.',
  'Automate my daily workflow.',
];

/// The Home tab: one input that takes any request.
///
/// It only collects the text and calls [onSubmit]; the app hands it to the Assistant, which plans and runs it. Nothing
/// here chooses a plugin, a tool or a device.
class HomeScreen extends StatefulWidget {
  /// Creates the Home screen.
  const HomeScreen({
    super.key,
    required this.onSubmit,
    this.examples = kHomeExamples,
    this.overview,
    this.onOpenTasks,
    this.onOpenDevices,
    this.onOpenSchedules,
    this.onOpenSession,
    this.availability,
    this.onOpenCapabilities,
    this.savedPrompts,
  });

  /// Called with the trimmed request when the user sends it.
  final ValueChanged<String> onSubmit;

  /// Example requests offered as chips.
  final List<String> examples;

  /// What is running, which devices are up, recent conversations and what is scheduled. Without it only the input shows.
  final HomeOverview? overview;

  /// Opens the task list.
  final VoidCallback? onOpenTasks;

  /// Opens the device list.
  final VoidCallback? onOpenDevices;

  /// Opens the schedules.
  final VoidCallback? onOpenSchedules;

  /// Opens the conversation with this id.
  final ValueChanged<String>? onOpenSession;

  /// What plugins the user has; without it there is no starter gallery.
  final PluginAvailability? availability;

  /// Opens the Capabilities tab.
  final VoidCallback? onOpenCapabilities;

  /// The user's saved prompts; without it there is no save button and no saved list.
  final SavedPromptsController? savedPrompts;

  @override
  State<HomeScreen> createState() => _HomeScreenState();
}

class _HomeScreenState extends State<HomeScreen> {
  final _controller = TextEditingController();

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  void _submit() {
    final text = _controller.text.trim();
    if (text.isEmpty) return;
    _controller.clear();
    widget.onSubmit(text);
  }

  Future<void> _save() async {
    final text = _controller.text.trim();
    final saved = widget.savedPrompts;
    if (text.isEmpty || saved == null) return;
    final messenger = ScaffoldMessenger.maybeOf(context);
    final ok = await saved.save(text);
    messenger?.showSnackBar(SnackBar(content: Text(ok ? 'Saved.' : (saved.error ?? 'Could not save this request.'))));
  }

  void _useExample(String text) {
    _controller.text = text;
    _controller.selection = TextSelection.collapsed(offset: text.length);
  }

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _quiet(context);
    final scheme = Theme.of(context).colorScheme;
    final textTheme = Theme.of(context).textTheme;
    return HudScaffold(
      appBar: const HudAppBar(title: 'Home', automaticallyImplyLeading: false),
      body: Center(
        child: SingleChildScrollView(
          padding: const EdgeInsets.all(PaiSpacing.xl),
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 720),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                const ArcReactorOrb(state: OrbState.idle, size: 96),
                const SizedBox(height: PaiSpacing.lg),
                Text(
                  'ALL YOU NEED IS ONE.',
                  textAlign: TextAlign.center,
                  style: textTheme.titleLarge?.copyWith(color: scheme.primary, letterSpacing: 4),
                ),
                const SizedBox(height: PaiSpacing.sm),
                Text('Just ask. PAI makes it happen.', textAlign: TextAlign.center, style: textTheme.titleMedium),
                const SizedBox(height: PaiSpacing.xs),
                Text(
                  'Your AI assistant across every device, application and environment.',
                  textAlign: TextAlign.center,
                  style: textTheme.bodyMedium?.copyWith(color: scheme.onSurfaceVariant),
                ),
                const SizedBox(height: PaiSpacing.xl),
                _composer(),
                const SizedBox(height: PaiSpacing.lg),
                Wrap(
                  alignment: WrapAlignment.center,
                  spacing: PaiSpacing.sm,
                  runSpacing: PaiSpacing.sm,
                  children: [
                    for (final text in widget.examples)
                      ActionChip(
                        label: Text(text),
                        avatar: Icon(Icons.north_east, size: 14, color: scheme.primary),
                        onPressed: () => _useExample(text),
                      ),
                  ],
                ),
                ..._sections(),
              ],
            ),
          ),
        ),
      ),
    );
  }

  /// The request input, with the save button when saved prompts are available.
  Widget _composer() => PaiComposer(
    controller: _controller,
    onSubmit: _submit,
    fieldKey: const Key('home-input'),
    sendKey: const Key('home-send'),
    actions: [
      if (widget.savedPrompts != null)
        HudIconButton(
          key: const Key('home-save'),
          tooltip: 'Save this request',
          icon: Icons.bookmark_add_outlined,
          onPressed: _save,
        ),
    ],
  );

  /// Saved prompts, starter gallery and the overview, in that order; each only when its data source exists.
  List<Widget> _sections({bool animate = false, int firstIndex = 0}) {
    var index = firstIndex;
    Widget enter(Widget child) => animate ? FadeSlideIn(index: index++, child: child) : child;
    return [
      if (widget.savedPrompts != null) ...[
        const SizedBox(height: PaiSpacing.lg),
        enter(SavedPromptsSection(controller: widget.savedPrompts!, onUse: _useExample)),
      ],
      if (widget.availability != null) ...[
        const SizedBox(height: PaiSpacing.lg),
        enter(
          StarterGallery(
            availability: widget.availability!,
            onUse: _useExample,
            onOpenCapabilities: widget.onOpenCapabilities ?? () {},
          ),
        ),
      ],
      if (widget.overview != null) ...[
        const SizedBox(height: PaiSpacing.xl),
        enter(
          HomeSections(
            overview: widget.overview!,
            onOpenTasks: widget.onOpenTasks ?? () {},
            onOpenDevices: widget.onOpenDevices ?? () {},
            onOpenSchedules: widget.onOpenSchedules ?? () {},
            onOpenSession: widget.onOpenSession ?? (_) {},
          ),
        ),
      ],
    ];
  }

  /// The quiet look: a calm hero, the composer as the one prominent thing, suggestions that never truncate (one
  /// scrolling line on narrow screens), then the overview; everything enters in a short stagger.
  Widget _quiet(BuildContext context) {
    final textTheme = Theme.of(context).textTheme;
    return HudScaffold(
      appBar: const HudAppBar(title: 'Home', automaticallyImplyLeading: false),
      body: Center(
        child: SingleChildScrollView(
          padding: const EdgeInsets.fromLTRB(PaiSpacing.lg, PaiSpacing.lg, PaiSpacing.lg, PaiSpacing.xxl),
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 720),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                const FadeSlideIn(
                  child: Center(child: ArcReactorOrb(state: OrbState.idle, size: 64)),
                ),
                const SizedBox(height: PaiSpacing.lg),
                FadeSlideIn(
                  index: 1,
                  child: Column(
                    children: [
                      Text('All you need is one.', textAlign: TextAlign.center, style: textTheme.headlineLarge),
                      const SizedBox(height: PaiSpacing.sm),
                      Text(
                        'Just ask. PAI makes it happen.',
                        textAlign: TextAlign.center,
                        style: textTheme.bodyLarge?.copyWith(color: context.pai.muted),
                      ),
                    ],
                  ),
                ),
                const SizedBox(height: PaiSpacing.xl),
                FadeSlideIn(index: 2, child: _composer()),
                const SizedBox(height: PaiSpacing.md),
                FadeSlideIn(
                  index: 3,
                  child: _Suggestions(examples: widget.examples, onUse: _useExample),
                ),
                ..._sections(animate: true, firstIndex: 4),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

/// Example requests as quiet chips: one horizontally scrolling line on narrow screens (no chip is ever cut off),
/// a centred wrap on wide ones.
class _Suggestions extends StatelessWidget {
  const _Suggestions({required this.examples, required this.onUse});
  final List<String> examples;
  final ValueChanged<String> onUse;

  @override
  Widget build(BuildContext context) {
    Widget chip(String text) => ActionChip(
      label: Text(text),
      avatar: Icon(Icons.auto_awesome_outlined, size: 16, color: context.design.accent),
      onPressed: () => onUse(text),
    );
    return LayoutBuilder(
      builder: (context, box) {
        if (box.maxWidth >= 560) {
          return Wrap(
            alignment: WrapAlignment.center,
            spacing: PaiSpacing.sm,
            runSpacing: 0, // each chip already has a padded (48 px) tap target
            children: [for (final e in examples) chip(e)],
          );
        }
        return SizedBox(
          height: kMinTouch,
          child: ListView.separated(
            scrollDirection: Axis.horizontal,
            itemCount: examples.length,
            separatorBuilder: (_, _) => const SizedBox(width: PaiSpacing.sm),
            itemBuilder: (_, i) => Center(child: chip(examples[i])),
          ),
        );
      },
    );
  }
}
