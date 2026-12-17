import 'package:flutter/material.dart';

import '../../services/voice/voice_call.dart';
import '../../services/voice/voice_captions.dart';
import '../../services/voice/voice_controller.dart';
import '../theme/theme.dart';

/// Makes the app's [VoiceCall] reachable from any screen ([VoiceScreen.open] reads it).
class VoiceCallScope extends InheritedNotifier<VoiceCall> {
  const VoiceCallScope({super.key, required VoiceCall call, required super.child}) : super(notifier: call);

  static VoiceCall? maybeOf(BuildContext context) => context.getInheritedWidgetOfExactType<VoiceCallScope>()?.notifier;
}

/// The floating call bubble (PAI-FE-012): while a voice call runs and its screen is not showing, a draggable round
/// button floats above every screen. It pulses with the voice level, its colour says who is talking, the newest
/// caption line sits beside it, a tap returns to the voice screen and the small cross ends the call.
///
/// Put it above the navigator (MaterialApp.builder): it lays out in the app's whole window.
class VoiceCallBubbleLayer extends StatefulWidget {
  const VoiceCallBubbleLayer({super.key, required this.call, required this.onOpen, required this.child});

  final VoiceCall call;
  final VoidCallback onOpen;
  final Widget child;

  @override
  State<VoiceCallBubbleLayer> createState() => _VoiceCallBubbleLayerState();
}

class _VoiceCallBubbleLayerState extends State<VoiceCallBubbleLayer> {
  static const _size = 60.0;
  static const _margin = 12.0;
  Offset? _pos; // top-left of the bubble; null = the default corner
  bool _dragging = false;

  Offset _clamp(Offset p, Size area, EdgeInsets safe) => Offset(
    p.dx.clamp(_margin + safe.left, area.width - _size - _margin - safe.right),
    p.dy.clamp(_margin + safe.top, area.height - _size - _margin - safe.bottom),
  );

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: widget.call,
      builder: (context, child) {
        final c = widget.call.controller;
        final show = c != null && !widget.call.screenVisible;
        return Stack(
          children: [
            child!,
            // Above the navigator there is no Material: give the bubble one for its text style and ink.
            if (show)
              Positioned.fill(
                child: Material(type: MaterialType.transparency, child: _bubbleArea(context, c)),
              ),
          ],
        );
      },
      child: widget.child,
    );
  }

  Widget _bubbleArea(BuildContext context, VoiceController c) {
    return LayoutBuilder(
      builder: (context, box) {
        final area = Size(box.maxWidth, box.maxHeight);
        final mq = MediaQuery.maybeOf(context);
        final safe = (mq?.padding ?? EdgeInsets.zero) + const EdgeInsets.only(bottom: 64); // clear the tab bar
        final start = _pos ?? Offset(area.width - _size - _margin - safe.right, area.height * 0.62);
        final pos = _clamp(start, area, safe);
        final onRight = pos.dx + _size / 2 > area.width / 2;
        return Stack(
          children: [
            Positioned(
              // On the right half the caption grows to the left, so anchor the bubble's right edge.
              left: onRight ? null : pos.dx,
              right: onRight ? area.width - pos.dx - _size : null,
              top: pos.dy,
              child: GestureDetector(
                onPanStart: (_) => setState(() => _dragging = true),
                onPanUpdate: (d) => setState(() => _pos = _clamp(pos + d.delta, area, safe)),
                onPanEnd: (_) => setState(() {
                  _dragging = false;
                  // Snap to the nearer side, like a call bubble.
                  final p = _pos ?? pos;
                  final left = p.dx + _size / 2 < area.width / 2;
                  _pos = _clamp(Offset(left ? 0 : area.width, p.dy), area, safe);
                }),
                child: ListenableBuilder(
                  listenable: c,
                  builder: (context, _) => _Bubble(
                    controller: c,
                    size: _size,
                    captionOnLeft: onRight,
                    showCaption: !_dragging,
                    onOpen: widget.onOpen,
                    onEnd: () => widget.call.end(),
                  ),
                ),
              ),
            ),
          ],
        );
      },
    );
  }
}

class _Bubble extends StatelessWidget {
  const _Bubble({
    required this.controller,
    required this.size,
    required this.captionOnLeft,
    required this.showCaption,
    required this.onOpen,
    required this.onEnd,
  });

  final VoiceController controller;
  final double size;
  final bool captionOnLeft;
  final bool showCaption;
  final VoidCallback onOpen;
  final VoidCallback onEnd;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final c = controller;
    final phase = VoiceCall.phaseOf(c);
    final failed = c.error != null && !c.active;
    final color = failed
        ? p.red
        : phase == 'muted'
        ? p.amber
        : phase == 'speaking'
        ? d.accent
        : phase == 'thinking'
        ? p.azure
        : p.green;
    final level = c.muted || !c.active ? 0.0 : c.level.clamp(0.0, 1.0);
    final hud = d.brackets;
    final label = switch (phase) {
      'muted' => 'Voice call, muted',
      'thinking' => 'Voice call, PAI is thinking',
      'speaking' => 'Voice call, PAI is speaking',
      _ => 'Voice call, listening',
    };

    final orb = Semantics(
      button: true,
      label: '$label. Open the voice screen',
      excludeSemantics: true,
      child: GestureDetector(
        key: const Key('voice-bubble'),
        onTap: onOpen,
        child: SizedBox(
          width: size,
          height: size,
          child: Stack(
            clipBehavior: Clip.none,
            alignment: Alignment.center,
            children: [
              AnimatedContainer(
                duration: PaiMotion.durationOf(context, PaiMotion.quick),
                width: size * (0.86 + 0.14 * level),
                height: size * (0.86 + 0.14 * level),
                decoration: BoxDecoration(shape: BoxShape.circle, color: color.withValues(alpha: 0.22)),
              ),
              Container(
                width: size * 0.74,
                height: size * 0.74,
                decoration: BoxDecoration(
                  shape: BoxShape.circle,
                  color: hud ? d.raised : color,
                  border: hud ? Border.all(color: color, width: 1.6) : null,
                  boxShadow: d.raisedShadow,
                ),
                child: Icon(
                  c.muted ? Icons.mic_off_rounded : Icons.graphic_eq_rounded,
                  size: size * 0.34,
                  color: hud ? color : Colors.white,
                ),
              ),
              Positioned(
                top: -4,
                right: -4,
                child: Semantics(
                  button: true,
                  label: 'End the voice call',
                  excludeSemantics: true,
                  child: Material(
                    color: p.red,
                    shape: const CircleBorder(),
                    child: InkWell(
                      key: const Key('voice-bubble-end'),
                      customBorder: const CircleBorder(),
                      onTap: onEnd,
                      child: const SizedBox(
                        width: 22,
                        height: 22,
                        child: Icon(Icons.close_rounded, size: 14, color: Colors.white),
                      ),
                    ),
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );

    final line = c.captions.latest;
    if (!showCaption || line == null) return orb;
    final who = line.speaker == VoiceSpeaker.user ? 'You' : 'PAI';
    final caption = GestureDetector(
      onTap: onOpen,
      child: Container(
        key: const Key('voice-bubble-caption'),
        constraints: const BoxConstraints(maxWidth: 220),
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
        decoration: BoxDecoration(
          color: d.raised,
          borderRadius: BorderRadius.circular(hud ? 6 : 14),
          border: Border.all(color: hud ? color.withValues(alpha: 0.6) : d.hairline),
          boxShadow: d.raisedShadow,
        ),
        child: Text.rich(
          TextSpan(
            children: [
              TextSpan(
                text: '${d.uppercaseLabels ? who.toUpperCase() : who}  ',
                style: TextStyle(
                  fontWeight: FontWeight.w700,
                  color: line.speaker == VoiceSpeaker.user ? p.muted : d.accentText,
                ),
              ),
              TextSpan(text: line.text),
            ],
          ),
          maxLines: 2,
          overflow: TextOverflow.ellipsis,
          style: TextStyle(fontSize: 13, height: 1.35, color: p.strong),
        ),
      ),
    );
    // The caption must not widen the draggable box's hit area beyond the bubble: lay it out to the side.
    return Row(
      mainAxisSize: MainAxisSize.min,
      textDirection: captionOnLeft ? TextDirection.rtl : TextDirection.ltr,
      children: [orb, const SizedBox(width: 8), caption],
    );
  }
}
