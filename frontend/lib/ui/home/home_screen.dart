import 'package:flutter/material.dart';

import '../../home/home_overview.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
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
                Row(
                  children: [
                    Expanded(
                      child: TextField(
                        key: const Key('home-input'),
                        controller: _controller,
                        textInputAction: TextInputAction.send,
                        onSubmitted: (_) => _submit(),
                        style: textTheme.bodyLarge,
                        decoration: InputDecoration(
                          hintText: 'What would you like me to do?',
                          prefixIcon: Icon(Icons.chevron_right, color: scheme.primary),
                        ),
                      ),
                    ),
                    const SizedBox(width: PaiSpacing.sm),
                    if (widget.savedPrompts != null) ...[
                      HudIconButton(
                        key: const Key('home-save'),
                        tooltip: 'Save this request',
                        icon: Icons.bookmark_add_outlined,
                        onPressed: _save,
                      ),
                      const SizedBox(width: PaiSpacing.sm),
                    ],
                    HudIconButton(
                      key: const Key('home-send'),
                      tooltip: 'Send',
                      icon: Icons.arrow_upward_rounded,
                      onPressed: _submit,
                    ),
                  ],
                ),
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
                if (widget.savedPrompts != null) ...[
                  const SizedBox(height: PaiSpacing.lg),
                  SavedPromptsSection(controller: widget.savedPrompts!, onUse: _useExample),
                ],
                if (widget.availability != null) ...[
                  const SizedBox(height: PaiSpacing.lg),
                  StarterGallery(
                    availability: widget.availability!,
                    onUse: _useExample,
                    onOpenCapabilities: widget.onOpenCapabilities ?? () {},
                  ),
                ],
                if (widget.overview != null) ...[
                  const SizedBox(height: PaiSpacing.xl),
                  HomeSections(
                    overview: widget.overview!,
                    onOpenTasks: widget.onOpenTasks ?? () {},
                    onOpenDevices: widget.onOpenDevices ?? () {},
                    onOpenSchedules: widget.onOpenSchedules ?? () {},
                    onOpenSession: widget.onOpenSession ?? (_) {},
                  ),
                ],
              ],
            ),
          ),
        ),
      ),
    );
  }
}
