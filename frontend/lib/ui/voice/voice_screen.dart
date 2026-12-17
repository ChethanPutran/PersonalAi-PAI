import 'package:flutter/material.dart';

import '../../chat/chat_service.dart';
import '../../services/voice/voice_controller.dart';
import '../../services/voice/voice_events.dart';
import '../../services/voice/voice_socket.dart';
import '../../services/voice/voice_tuning.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';
import 'voice_captions_view.dart';

part 'voice_quiet.dart';

/// Full-screen, hands-free voice conversation (ChatGPT-voice style).
///
/// Like the captions of a video call, it shows both sides live under the orb ([VoiceCaptionsView], ISS-0387):
/// your words while you say them, PAI's reply while it is being spoken. Both sides of every turn are also
/// stored in the chat session by the server, so the text is in the chat when you come back.
///
/// Push it with [VoiceScreen.open]; it returns when the user ends the call so the
/// caller can refresh the chat (voice turns are stored in the same session).
class VoiceScreen extends StatefulWidget {
  final VoiceController? controller; // injectable for tests
  final ChatService? chat;
  final String deviceId;
  final VoiceTuning initialTuning;

  const VoiceScreen({
    super.key,
    this.controller,
    this.chat,
    required this.deviceId,
    this.initialTuning = const VoiceTuning(),
  }) : assert(controller != null || chat != null, 'pass a controller, or a ChatService to build one');

  static Future<void> open(BuildContext context, {required ChatService chat, required String deviceId}) async {
    final tuning = await VoiceTuningStore.load(); // the user's saved choices go out in session.start
    if (!context.mounted) return;
    return Navigator.of(context).push<void>(
      MaterialPageRoute(
        fullscreenDialog: true,
        builder: (_) => VoiceScreen(chat: chat, deviceId: deviceId, initialTuning: tuning),
      ),
    );
  }

  @override
  State<VoiceScreen> createState() => _VoiceScreenState();
}

class _VoiceScreenState extends State<VoiceScreen> {
  late final VoiceController _c;
  final _typed = TextEditingController();
  bool _showKeyboard = false;

  @override
  void initState() {
    super.initState();
    _c =
        widget.controller ??
        VoiceController.create(
          api: widget.chat!.api,
          chat: widget.chat!,
          deviceId: widget.deviceId,
          tuning: widget.initialTuning,
        );
    _c.start();
  }

  @override
  void dispose() {
    _typed.dispose();
    _c.dispose();
    super.dispose();
  }

  void _openTuning() {
    showModalBottomSheet<void>(
      useRootNavigator: true,
      context: context,
      builder: (_) => _TuningSheet(
        initial: _c.tuning,
        onChanged: (t) {
          _c.setTuning(t);
          VoiceTuningStore.save(t);
        },
      ),
    );
  }

  Future<void> _end() async {
    await _c.stop();
    if (mounted) Navigator.of(context).pop();
  }

  String get _label {
    if (_c.error != null && !_c.active) return 'Not connected';
    switch (_c.connection) {
      case VoiceConnection.connecting:
        return 'Connecting…';
      case VoiceConnection.reconnecting:
        return 'Reconnecting…';
      default:
    }
    if (_c.muted) return 'Muted';
    if (!_c.ready) return 'Getting ready…';
    return switch (_c.state) {
      VoiceState.idle => 'Listening',
      VoiceState.listening => 'Listening…',
      VoiceState.thinking => _c.statusMessage.isNotEmpty ? _c.statusMessage : 'Thinking…',
      VoiceState.speaking => 'Speaking',
    };
  }

  OrbState get _orbState {
    if (_c.muted || !_c.active) return OrbState.idle;
    return switch (_c.state) {
      VoiceState.idle => OrbState.listening, // hands-free: the mic is open between turns
      VoiceState.listening => OrbState.listening,
      VoiceState.thinking => OrbState.thinking,
      VoiceState.speaking => OrbState.speaking,
    };
  }

  void _set(VoidCallback change) => setState(change);

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets)
      return ListenableBuilder(listenable: _c, builder: (context, _) => _quietBuild(context));
    final scheme = Theme.of(context).colorScheme;
    return ListenableBuilder(
      listenable: _c,
      builder: (context, _) {
        final speaking = _c.state == VoiceState.speaking;
        final orb = _orbState;
        final shortest = MediaQuery.sizeOf(context).shortestSide;
        final captioned = !_c.captions.isEmpty;
        // Once there are captions the orb makes room for them.
        final orbSize = captioned ? (shortest * 0.44).clamp(150.0, 230.0) : (shortest * 0.72).clamp(200.0, 340.0);
        final labelColor = _c.error != null && !_c.active
            ? scheme.error
            : _c.muted
            ? PaiColors.amber
            : orb.color;
        return HudScaffold(
          body: SafeArea(
            child: Center(
              child: ConstrainedBox(
                constraints: const BoxConstraints(maxWidth: 640),
                child: Column(
                  children: [
                    Padding(
                      padding: const EdgeInsets.fromLTRB(8, 4, 8, 0),
                      child: Row(
                        children: [
                          HudIconButton(tooltip: 'Close', icon: Icons.keyboard_arrow_down, onPressed: _end),
                          const Spacer(),
                          Text(
                            'VOICE LINK',
                            style: Theme.of(
                              context,
                            ).textTheme.labelMedium?.copyWith(color: scheme.onSurfaceVariant, letterSpacing: 4),
                          ),
                          const Spacer(),
                          HudIconButton(tooltip: 'Microphone settings', icon: Icons.tune, onPressed: _openTuning),
                          HudIconButton(
                            tooltip: 'Type instead',
                            icon: _showKeyboard ? Icons.keyboard_hide_outlined : Icons.keyboard_outlined,
                            active: _showKeyboard,
                            onPressed: () => setState(() => _showKeyboard = !_showKeyboard),
                          ),
                        ],
                      ),
                    ),
                    Expanded(
                      flex: captioned ? 3 : 5,
                      child: Center(
                        child: GestureDetector(
                          behavior: HitTestBehavior.opaque,
                          onTap: speaking ? _c.interrupt : null,
                          child: ArcReactorOrb(state: orb, level: _c.muted || !_c.active ? 0 : _c.level, size: orbSize),
                        ),
                      ),
                    ),
                    Text(
                      _label,
                      textAlign: TextAlign.center,
                      style: TextStyle(
                        fontFamily: PaiFonts.display,
                        fontSize: 17,
                        fontWeight: FontWeight.w600,
                        letterSpacing: 4,
                        color: labelColor,
                      ),
                    ),
                    const SizedBox(height: 14),
                    Expanded(
                      flex: captioned ? 5 : 3,
                      child: Column(
                        children: [
                          _ErrorNote(error: _c.error),
                          Expanded(child: VoiceCaptionsView(lines: _c.captions.lines)),
                        ],
                      ),
                    ),
                    if (_showKeyboard)
                      Padding(
                        padding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
                        child: HudTextField(
                          controller: _typed,
                          hint: 'Type a message…',
                          icon: Icons.keyboard_outlined,
                          textInputAction: TextInputAction.send,
                          onSubmitted: (v) {
                            _c.sendText(v);
                            _typed.clear();
                          },
                        ),
                      ),
                    Padding(
                      padding: const EdgeInsets.fromLTRB(24, 8, 24, 24),
                      child: Row(
                        mainAxisAlignment: MainAxisAlignment.spaceEvenly,
                        children: [
                          _RoundButton(
                            icon: _c.muted ? Icons.mic_off : Icons.mic,
                            label: _c.muted ? 'Unmute' : 'Mute',
                            selected: _c.muted,
                            onPressed: _c.toggleMute,
                          ),
                          _RoundButton(
                            icon: Icons.stop_rounded,
                            label: 'Stop',
                            onPressed: speaking || _c.state == VoiceState.thinking ? _c.interrupt : null,
                          ),
                          _RoundButton(icon: Icons.call_end, label: 'End', danger: true, onPressed: _end),
                        ],
                      ),
                    ),
                  ],
                ),
              ),
            ),
          ),
        );
      },
    );
  }
}

/// Shown above the captions when something went wrong (no microphone, connection lost...).
class _ErrorNote extends StatelessWidget {
  final String? error;
  const _ErrorNote({required this.error});

  @override
  Widget build(BuildContext context) {
    final e = error;
    if (e == null) return const SizedBox.shrink();
    final scheme = Theme.of(context).colorScheme;
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 28),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(Icons.error_outline, size: 18, color: scheme.error),
          const SizedBox(width: 8),
          Flexible(
            child: Text(
              e,
              textAlign: TextAlign.center,
              style: Theme.of(context).textTheme.bodyMedium?.copyWith(color: scheme.error),
            ),
          ),
        ],
      ),
    );
  }
}

class _RoundButton extends StatelessWidget {
  final IconData icon;
  final String label;
  final VoidCallback? onPressed;
  final bool selected;
  final bool danger;
  const _RoundButton({
    required this.icon,
    required this.label,
    required this.onPressed,
    this.selected = false,
    this.danger = false,
  });

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final color = danger
        ? scheme.error
        : selected
        ? PaiColors.amber
        : scheme.primary;
    return Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        HudIconButton(
          icon: icon,
          tooltip: label,
          onPressed: onPressed,
          color: color,
          filled: selected || danger,
          active: true,
          size: 64,
        ),
        const SizedBox(height: 6),
        Text(
          label.toUpperCase(),
          style: Theme.of(context).textTheme.labelSmall?.copyWith(
            color: onPressed == null ? scheme.onSurfaceVariant.withValues(alpha: 0.5) : scheme.onSurfaceVariant,
            letterSpacing: 2,
          ),
        ),
      ],
    );
  }
}

/// Two plain choices; each change applies to the live call at once and is remembered on this device.
class _TuningSheet extends StatefulWidget {
  final VoiceTuning initial;
  final ValueChanged<VoiceTuning> onChanged;
  const _TuningSheet({required this.initial, required this.onChanged});

  @override
  State<_TuningSheet> createState() => _TuningSheetState();
}

class _TuningSheetState extends State<_TuningSheet> {
  late VoiceTuning _t = widget.initial;

  void _set(VoiceTuning t) {
    setState(() => _t = t);
    widget.onChanged(t);
  }

  @override
  Widget build(BuildContext context) {
    final label = Theme.of(context).textTheme.titleSmall;
    final hint = Theme.of(context).textTheme.bodySmall;
    return SafeArea(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(20, 16, 20, 20),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text('Microphone sensitivity', style: label),
            Text('High hears a quiet voice or a far microphone. Low ignores a noisy room.', style: hint),
            const SizedBox(height: 8),
            SegmentedButton<VoiceSensitivity>(
              key: const Key('voice-sensitivity'),
              segments: const [
                ButtonSegment(value: VoiceSensitivity.low, label: Text('Low')),
                ButtonSegment(value: VoiceSensitivity.normal, label: Text('Normal')),
                ButtonSegment(value: VoiceSensitivity.high, label: Text('High')),
              ],
              selected: {_t.sensitivity},
              onSelectionChanged: (s) => _set(_t.copyWith(sensitivity: s.first)),
            ),
            const SizedBox(height: 20),
            Text('Pause before PAI answers', style: label),
            Text('Quick replies sooner after you stop. Relaxed waits for slower speakers.', style: hint),
            const SizedBox(height: 8),
            SegmentedButton<VoicePause>(
              key: const Key('voice-pause'),
              segments: const [
                ButtonSegment(value: VoicePause.quick, label: Text('Quick')),
                ButtonSegment(value: VoicePause.normal, label: Text('Normal')),
                ButtonSegment(value: VoicePause.relaxed, label: Text('Relaxed')),
              ],
              selected: {_t.pause},
              onSelectionChanged: (s) => _set(_t.copyWith(pause: s.first)),
            ),
          ],
        ),
      ),
    );
  }
}
