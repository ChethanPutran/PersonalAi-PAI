import 'dart:async';

import 'package:flutter/material.dart';

import '../../chat/dictation.dart';
import '../../home/home_overview.dart';
import '../../models/device.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';
import '../../home/plugin_availability.dart';
import '../../home/saved_prompts_controller.dart';
import '../notifications/pai_notifications.dart';
import '../notifications/quiet_notifications.dart';
import '../search/pai_search.dart';
import '../search/quiet_search.dart';
import '../shell/pai_quiet_shell.dart' show paiInitials;
import 'home_quiet.dart';
import 'home_sections.dart';
import 'saved_prompts_section.dart';
import 'saved_prompts_page.dart';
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
    this.onOpenAccount,
    this.accountName,
    this.onAttach,
    this.onVoice,
    this.dictation,
    this.devices,
    this.search,
    this.notifications,
    this.onOpenNotification,
  });

  /// The app-wide search: the phone's search button opens it (quiet look; desktop searches from the sidebar).
  /// Null hides the button.
  final PaiSearch? search;

  /// The notifications the bell opens (quiet look); null keeps the older menu built from [overview].
  final PaiNotifications? notifications;

  /// Opens what a notification is about.
  final ValueChanged<PaiNotification>? onOpenNotification;

  /// The composer's attach button (quiet look): hands the draft to the Assistant, which opens the file browser there
  /// (files go with a chat message). Null hides the button.
  final ValueChanged<String>? onAttach;

  /// Opens the voice conversation: the mic's action where the device cannot dictate. Null with no dictation hides it.
  final VoidCallback? onVoice;

  /// Speech-to-text for the mic; null uses the device's own recogniser.
  final Dictation? dictation;

  /// The user's devices, for the composer's device chip. Null hides the chip.
  final List<DeviceInfo> Function()? devices;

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

  /// Opens the account settings (the phone's avatar button, quiet look); `null` = no button.
  final VoidCallback? onOpenAccount;

  /// The signed-in person's name, for the avatar's initials.
  final String? accountName;

  @override
  State<HomeScreen> createState() => _HomeScreenState();
}

class _HomeScreenState extends State<HomeScreen> {
  final _controller = TextEditingController();
  final _composerFocus = FocusNode(debugLabel: 'home request');
  late final Dictation _dictation = widget.dictation ?? SpeechDictation();
  bool _dictating = false;
  String _dictationBase = '';

  @override
  void dispose() {
    if (_dictating) unawaited(_dictation.stop());
    _controller.dispose();
    _composerFocus.dispose();
    super.dispose();
  }

  /// The mic: words appear in the request box as they are recognised (never sent by themselves); where the device
  /// cannot dictate, the voice conversation opens instead.
  Future<void> _speak() async {
    if (!_dictation.supported) {
      widget.onVoice?.call();
      return;
    }
    if (_dictating) {
      await _dictation.stop();
      if (mounted) setState(() => _dictating = false);
      return;
    }
    if (!await _dictation.init()) {
      if (!mounted) return;
      ScaffoldMessenger.maybeOf(
        context,
      )?.showSnackBar(SnackBar(content: Text(_dictation.lastError ?? 'Dictation is not available.')));
      return;
    }
    final text = _controller.text;
    _dictationBase = text.isEmpty || text.endsWith(' ') ? text : '$text ';
    setState(() => _dictating = true);
    await _dictation.start(
      onText: (words, _) {
        if (!mounted) return;
        final t = _dictationBase + words;
        _controller.value = TextEditingValue(
          text: t,
          selection: TextSelection.collapsed(offset: t.length),
        );
      },
      onDone: () {
        if (mounted) setState(() => _dictating = false);
      },
    );
  }

  bool get _canSpeak => _dictation.supported || widget.onVoice != null;

  void _attach() {
    final draft = _controller.text.trim();
    _controller.clear();
    widget.onAttach?.call(draft);
  }

  /// Puts the cursor in the request box (New request).
  void _focusComposer() => _composerFocus.requestFocus();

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

  /// Saved prompts on their own page (the quiet look's toolbar link, or the phone's bookmark while the box is empty):
  /// boards SavedPrompts / PhoneSavedPrompts. Using one fills the request box and comes back; nothing is sent.
  Future<void> _openSavedPrompts() {
    final saved = widget.savedPrompts;
    if (saved == null) return Future.value();
    if (!saved.isLoaded) unawaited(saved.load());
    return Navigator.of(context).push<void>(
      MaterialPageRoute<void>(
        builder: (page) => SavedPromptsPage(
          controller: saved,
          availability: widget.availability,
          onOpenCapabilities: () {
            Navigator.of(page).pop();
            widget.onOpenCapabilities?.call();
          },
          onUse: (text) {
            _useExample(text);
            Navigator.of(page).pop();
          },
        ),
      ),
    );
  }

  void _openNotifications() =>
      QuietNotificationsPage.open(context, widget.notifications!, widget.onOpenNotification ?? (_) {});

  /// The phone header's buttons: search and the bell (when the app gives them), then the account [avatar].
  Widget? _phoneHeaderActions(Widget? avatar) {
    final buttons = <Widget>[
      if (widget.search != null)
        PaiIconButton(
          key: const Key('home-search'),
          glyph: PaiGlyphs.search,
          tooltip: 'Search',
          size: 44,
          iconSize: 22,
          onPressed: () => QuietSearchView.open(context, widget.search!),
        ),
      if (widget.notifications != null)
        QuietBellButton(feed: widget.notifications!, onPressed: _openNotifications, size: 44, iconSize: 22),
    ];
    if (buttons.isEmpty) return avatar;
    return Row(
      mainAxisSize: MainAxisSize.min,
      children: [
        // The board's 44 px targets sit 6 px into the gap, so the glyphs line up with the avatar.
        for (final b in buttons) Transform.translate(offset: const Offset(0, -4), child: b),
        if (avatar != null) ...[const SizedBox(width: 6), avatar],
      ],
    );
  }

  /// The quiet look, as in the reviewed mockups (PAI-FE-011). Desktop: a toolbar (Saved prompts, New request), the
  /// greeting and a summary of what is going on, the request box, four suggestions, then "Running now" beside
  /// "Devices". Phone: a large greeting with the account button, the request box, the first approval waiting, three
  /// suggestions and "Running now".
  Widget _quiet(BuildContext context) {
    final phone = paiIsPhone(context);
    final overview = widget.overview;
    final greeting = homeGreeting(PaiClock.now());
    Widget composer({required String hint}) => PaiComposer(
      controller: _controller,
      onSubmit: _submit,
      hint: hint,
      fieldKey: const Key('home-input'),
      sendKey: const Key('home-send'),
      focusNode: _composerFocus,
      leading: [
        if (widget.onAttach != null)
          PaiIconButton(
            key: const Key('home-attach'),
            glyph: PaiGlyphs.attach,
            tooltip: 'Attach a file',
            onPressed: _attach,
            size: phone ? 36 : 30,
            round: false,
          ),
        if (widget.devices != null) PaiDeviceChip(devices: widget.devices!, showIcon: !phone),
      ],
      actions: [
        if (_canSpeak)
          PaiIconButton(
            key: const Key('home-speak'),
            glyph: _dictating ? PaiGlyphs.stop : PaiGlyphs.mic,
            tooltip: _dictating ? 'Stop dictating' : (_dictation.supported ? 'Dictate' : 'Speak'),
            onPressed: _speak,
            size: phone ? 36 : 30,
          ),
        if (widget.savedPrompts != null)
          ValueListenableBuilder<TextEditingValue>(
            valueListenable: _controller,
            builder: (context, value, _) {
              // The phone has no toolbar: with an empty box the bookmark opens the saved prompts instead. On desktop
              // the toolbar has "Saved prompts", so the bookmark only appears once there is something to save.
              final empty = value.text.trim().isEmpty;
              if (!phone && empty) return const SizedBox.shrink();
              final browse = phone && empty;
              return PaiIconButton(
                key: const Key('home-save'),
                glyph: PaiGlyphs.bookmark,
                tooltip: browse ? 'Saved prompts' : 'Save this request',
                onPressed: browse ? _openSavedPrompts : _save,
                size: phone ? 36 : 32,
              );
            },
          ),
      ],
    );

    Widget listenable(Widget Function() build) =>
        overview == null ? build() : ListenableBuilder(listenable: overview, builder: (_, _) => build());

    if (phone) {
      return Scaffold(
        backgroundColor: context.design.base,
        body: listenable(() {
          final waiting = overview?.activeTasks.where((t) => t.confirmation != null).toList() ?? const [];
          return ListView(
            padding: EdgeInsets.fromLTRB(20, 22, 20, 28 + MediaQuery.paddingOf(context).bottom),
            children: [
              FadeSlideIn(
                child: PaiLargeTitle(
                  greeting,
                  subtitle: overview == null ? null : homeSummary(overview, short: true),
                  trailing: _phoneHeaderActions(
                    widget.onOpenAccount == null
                        ? null
                        : Semantics(
                            button: true,
                            label: 'Account and settings',
                            excludeSemantics: true,
                            child: InkWell(
                              key: const Key('home-account'),
                              customBorder: const CircleBorder(),
                              onTap: widget.onOpenAccount,
                              child: Padding(
                                padding: const EdgeInsets.only(top: 2),
                                child: PaiAvatar(paiInitials(widget.accountName), size: 36),
                              ),
                            ),
                          ),
                  ),
                ),
              ),
              const SizedBox(height: 20),
              FadeSlideIn(index: 1, child: composer(hint: 'Ask PAI to do something…')),
              if (waiting.isNotEmpty) ...[
                const SizedBox(height: 20),
                FadeSlideIn(
                  index: 2,
                  child: HomeNeedsYouCard(
                    task: waiting.first,
                    deviceName: overview!.deviceName(waiting.first.deviceId),
                    onReview: widget.onOpenTasks ?? () {},
                  ),
                ),
              ],
              const SizedBox(height: 20),
              FadeSlideIn(
                index: 3,
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    const PaiSectionHeader('Try'),
                    const SizedBox(height: 10),
                    HomeSuggestionCards(onUse: _useExample),
                  ],
                ),
              ),
              if (overview != null) ...[
                const SizedBox(height: 20),
                FadeSlideIn(
                  index: 4,
                  child: HomeRunningNow(
                    overview: overview,
                    onOpenTasks: widget.onOpenTasks ?? () {},
                    limit: 3,
                    compact: true,
                    // The approval in the card above is not listed twice.
                    excludeId: waiting.isEmpty ? null : waiting.first.id,
                  ),
                ),
              ],
            ],
          );
        }),
      );
    }

    return Scaffold(
      backgroundColor: context.design.base,
      body: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          PaiPageHeader(
            title: 'Home',
            actions: [
              if (widget.savedPrompts != null)
                PaiPillButton(
                  key: const Key('home-saved-prompts'),
                  label: 'Saved prompts',
                  glyph: PaiGlyphs.bookmark,
                  filled: false,
                  plain: true,
                  radius: 8,
                  onPressed: _openSavedPrompts,
                ),
              if (widget.notifications != null)
                QuietBellButton(feed: widget.notifications!, onPressed: _openNotifications)
              else if (overview != null)
                HomeNotificationsButton(overview: overview, onOpenTasks: widget.onOpenTasks ?? () {}),
              PaiPillButton(
                key: const Key('home-new-request'),
                label: 'New request',
                glyph: PaiGlyphs.plus,
                radius: 8,
                onPressed: () {
                  _controller.clear();
                  _focusComposer();
                },
              ),
            ],
          ),
          Expanded(
            child: listenable(
              () => SingleChildScrollView(
                padding: const EdgeInsets.fromLTRB(40, 36, 40, 32),
                child: Center(
                  child: ConstrainedBox(
                    constraints: const BoxConstraints(maxWidth: 920),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: [
                        FadeSlideIn(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Semantics(
                                header: true,
                                child: Text(
                                  greeting,
                                  style: TextStyle(
                                    fontSize: 30,
                                    fontWeight: FontWeight.w700,
                                    letterSpacing: -0.75,
                                    height: 1.2,
                                    color: context.pai.strong,
                                  ),
                                ),
                              ),
                              if (overview != null) ...[
                                const SizedBox(height: 6),
                                Text(homeSummary(overview), style: TextStyle(fontSize: 15, color: context.pai.muted)),
                              ],
                            ],
                          ),
                        ),
                        const SizedBox(height: 28),
                        FadeSlideIn(index: 1, child: composer(hint: 'Ask PAI to do something on any of your devices…')),
                        const SizedBox(height: 16),
                        FadeSlideIn(index: 2, child: HomeSuggestionCards(onUse: _useExample)),
                        if (overview != null) ...[
                          const SizedBox(height: 28),
                          FadeSlideIn(
                            index: 3,
                            child: LayoutBuilder(
                              builder: (context, box) {
                                final running = HomeRunningNow(
                                  overview: overview,
                                  onOpenTasks: widget.onOpenTasks ?? () {},
                                );
                                final devices = HomeDevicesList(
                                  overview: overview,
                                  onOpenDevices: widget.onOpenDevices ?? () {},
                                );
                                if (box.maxWidth < 640) {
                                  return Column(children: [running, const SizedBox(height: 24), devices]);
                                }
                                return Row(
                                  crossAxisAlignment: CrossAxisAlignment.start,
                                  children: [
                                    Expanded(flex: 145, child: running),
                                    const SizedBox(width: 24),
                                    Expanded(flex: 100, child: devices),
                                  ],
                                );
                              },
                            ),
                          ),
                        ],
                      ],
                    ),
                  ),
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }
}
