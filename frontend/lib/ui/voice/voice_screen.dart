import 'dart:async';

import 'package:flutter/material.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../../chat/chat_service.dart';
import '../../services/voice/voice_call.dart';
import '../../services/voice/voice_controller.dart';
import '../../services/voice/device/speech_models.dart';
import '../../services/voice/server_voices.dart';
import '../../services/voice/voice_events.dart';
import '../../services/voice/voice_socket.dart';
import '../../services/voice/voice_tuning.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';
import 'voice_call_bubble.dart';
import 'voice_captions_view.dart';
import 'speech_place_picker.dart';

part 'voice_quiet.dart';

/// Full-screen, hands-free voice conversation (ChatGPT-voice style).
///
/// Like the captions of a video call, it shows both sides live under the orb ([VoiceCaptionsView], ISS-0387):
/// your words while you say them, PAI's reply while it is being spoken. Both sides of every turn are also
/// stored in the chat session by the server, so the text is in the chat when you come back.
///
/// The call belongs to the app's [VoiceCall] (PAI-FE-012), not to this screen: going back or tapping the chevron
/// leaves the call running behind a floating bubble (tap it to come back); End stops it. Without a [VoiceCall]
/// (tests, embedding) the screen owns its controller and leaving it ends the call, as before.
///
/// Push it with [VoiceScreen.open]; it returns when the user leaves the screen so the caller can refresh the chat
/// (voice turns are stored in the same session).
class VoiceScreen extends StatefulWidget {
  final VoiceController? controller; // injectable for tests
  final ChatService? chat;
  final String deviceId;
  final VoiceTuning initialTuning;

  /// The app's call holder: with it the call outlives this screen.
  final VoiceCall? call;

  const VoiceScreen({
    super.key,
    this.controller,
    this.chat,
    required this.deviceId,
    this.initialTuning = const VoiceTuning(),
    this.call,
  }) : assert(controller != null || chat != null || call != null, 'pass a controller, a ChatService or a VoiceCall');

  static Future<void> open(BuildContext context, {required ChatService chat, required String deviceId}) async {
    final call = VoiceCallScope.maybeOf(context);
    if (call != null && call.screenVisible) return; // already showing
    final tuning = await VoiceTuningStore.load(); // the user's saved choices go out in session.start
    if (!context.mounted) return;
    return Navigator.of(context).push<void>(
      MaterialPageRoute(
        fullscreenDialog: true,
        builder: (_) => VoiceScreen(chat: chat, deviceId: deviceId, initialTuning: tuning, call: call),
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

  bool _askOverlay = false; // ask once, on the first leave, whether the bubble may float over other apps

  VoiceController _create() =>
      widget.controller ??
      VoiceController.create(
        api: widget.chat!.api,
        chat: widget.chat!,
        deviceId: widget.deviceId,
        tuning: widget.initialTuning,
      );

  @override
  void initState() {
    super.initState();
    final call = widget.call;
    if (call == null) {
      _c = _create();
      _c.start();
      return;
    }
    call.screenShown(); // before begin(): a call that fails to start must not be ended behind the screen's back
    final running = call.controller;
    _c = running ?? _create();
    if (running == null) unawaited(call.begin(() => _c));
    unawaited(_checkOverlayAsk(call));
  }

  static const overlayAskedKey = 'pai.voice.overlay_asked';

  Future<void> _checkOverlayAsk(VoiceCall call) async {
    if (!call.background.supportsOverlay) return;
    final prefs = await SharedPreferences.getInstance();
    if (prefs.getBool(overlayAskedKey) ?? false) return;
    if (await call.background.canDrawOverlays()) return;
    if (mounted) setState(() => _askOverlay = true);
  }

  @override
  void dispose() {
    _typed.dispose();
    final call = widget.call;
    if (call == null) {
      _c.dispose();
    } else {
      call.screenHidden(); // the call goes on behind the bubble
    }
    super.dispose();
  }

  /// Back / the chevron: with a call holder the call keeps running behind the bubble; without one it ends.
  Future<void> _leave() async {
    final call = widget.call;
    if (call == null || !_c.running) return _end();
    if (_askOverlay) {
      _askOverlay = false;
      await _offerOverlay(call);
    }
    if (mounted) Navigator.of(context).pop();
  }

  /// The first time a call is left on Android: explain the bubble over other apps and open the system setting.
  Future<void> _offerOverlay(VoiceCall call) async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setBool(overlayAskedKey, true);
    if (!mounted) return;
    final allow = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        key: const Key('voice-overlay-ask'),
        title: const Text('Keep the call bubble over other apps?'),
        content: const Text(
          'The call keeps running while you use other apps. To see it and end it from anywhere, Android needs '
          'you to allow PAI to display over other apps. Without it, the call is in the notification.',
        ),
        actions: [
          TextButton(onPressed: () => Navigator.of(ctx).pop(false), child: const Text('Not now')),
          FilledButton(onPressed: () => Navigator.of(ctx).pop(true), child: const Text('Open settings')),
        ],
      ),
    );
    if (allow ?? false) await call.background.requestOverlay();
  }

  void _openTuning() {
    showModalBottomSheet<void>(
      useRootNavigator: true,
      isScrollControlled: true,
      context: context,
      builder: (_) => _TuningSheet(
        initial: _c.tuning,
        onChanged: (t) {
          _c.setTuning(t);
          VoiceTuningStore.save(t);
        },
        models: widget.chat == null
            ? const {}
            : {for (final kind in SpeechKind.values) kind: SpeechModels.of(widget.chat!.api, kind)},
        serverVoices: widget.chat == null ? null : ServerVoices.of(widget.chat!.api),
        onServerVoice: _c.useServerVoice,
        onSpeechChanged: (kind) => unawaited(switch (kind) {
          SpeechKind.listening => _c.refreshListening(reopen: true),
          SpeechKind.speaking => _c.refreshSpeaking(reopen: true),
        }),
      ),
    );
  }

  Future<void> _end() async {
    final call = widget.call;
    if (call != null && call.controller == _c) {
      await call.end();
    } else {
      await _c.stop();
    }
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
    if (_c.approvals.isNotEmpty) return VoiceCall.approvalText;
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
  Widget build(BuildContext context) => PopScope(
    // System back leaves the call running, like the chevron; it is only held back to ask about the bubble once.
    canPop: widget.call == null || !_askOverlay,
    onPopInvokedWithResult: (didPop, _) {
      if (!didPop) unawaited(_leave());
    },
    child: _screen(context),
  );

  Widget _screen(BuildContext context) {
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
                          HudIconButton(
                            tooltip: widget.call == null ? 'Close' : 'Leave the call running',
                            icon: Icons.keyboard_arrow_down,
                            onPressed: _leave,
                          ),
                          const Spacer(),
                          Text(
                            'VOICE LINK',
                            style: Theme.of(context).textTheme.labelMedium
                                ?.copyWith(color: scheme.onSurfaceVariant, letterSpacing: 4),
                          ),
                          const Spacer(),
                          HudIconButton(tooltip: 'Voice settings', icon: Icons.tune, onPressed: _openTuning),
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

/// The voice screen's own settings; each change applies to the live call at once and is remembered on this device.
class _TuningSheet extends StatefulWidget {
  final VoiceTuning initial;
  final ValueChanged<VoiceTuning> onChanged;

  /// The speech models of this device; empty without a server connection to ask (tests, embedding).
  final Map<SpeechKind, SpeechModels> models;
  final ValueChanged<SpeechKind> onSpeechChanged;
  final ServerVoices? serverVoices;
  final ValueChanged<String> onServerVoice;
  const _TuningSheet({
    required this.initial,
    required this.onChanged,
    required this.models,
    required this.onSpeechChanged,
    required this.serverVoices,
    required this.onServerVoice,
  });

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
    // Scrolls: with the third choice the sheet no longer fits a small phone.
    return SafeArea(
      child: SingleChildScrollView(
        padding: const EdgeInsets.fromLTRB(20, 16, 20, 20),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text('Voice settings', style: Theme.of(context).textTheme.titleMedium),
            const SizedBox(height: 4),
            SwitchListTile(
              key: const Key('voice-spoken-status'),
              contentPadding: EdgeInsets.zero,
              title: Text('Say steps aloud', style: label),
              subtitle: Text(
                'Speaks each step, like "Searching the web", and reminds you when PAI is still waiting for your '
                'approval. You approve on the screen, never by voice.',
                style: hint,
              ),
              value: _t.spokenStatus,
              onChanged: (v) => _set(_t.copyWith(spokenStatus: v)),
            ),
            const SizedBox(height: 12),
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
            for (final MapEntry(key: kind, value: models) in widget.models.entries) ...[
              const SizedBox(height: 12),
              SpeechPlacePicker(
                models: models,
                onChanged: () => widget.onSpeechChanged(kind),
                serverVoices: widget.serverVoices,
                onServerVoice: widget.onServerVoice,
              ),
            ],
          ],
        ),
      ),
    );
  }
}
