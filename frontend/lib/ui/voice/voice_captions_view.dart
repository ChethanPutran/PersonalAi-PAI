import 'package:flutter/material.dart';

import '../../services/voice/voice_captions.dart';
import '../theme/theme.dart';

/// The live captions of a voice call (ISS-0387): every line is labelled You / PAI, the user's lines on the right,
/// PAI's on the left, newest at the bottom. A line still being said is drawn lighter and ends in an ellipsis.
///
/// The list is reversed, so it stays pinned to the newest line on its own and keeps the place when the user
/// scrolls up to read. Reads the look from [PaiDesign] (labels upper-case in the HUD), never by name.
class VoiceCaptionsView extends StatelessWidget {
  const VoiceCaptionsView({super.key, required this.lines, this.padding = const EdgeInsets.symmetric(horizontal: 20)});

  final List<VoiceCaption> lines;
  final EdgeInsets padding;

  @override
  Widget build(BuildContext context) {
    if (lines.isEmpty) return const SizedBox.shrink();
    return ShaderMask(
      // Fade the oldest lines out at the top instead of cutting them.
      shaderCallback: (r) => const LinearGradient(
        begin: Alignment.topCenter,
        end: Alignment.bottomCenter,
        colors: [Colors.transparent, Colors.black, Colors.black],
        stops: [0, 0.14, 1],
      ).createShader(r),
      blendMode: BlendMode.dstIn,
      child: ListView.builder(
        key: const Key('voice-captions'),
        reverse: true,
        padding: padding.copyWith(top: 24, bottom: 8),
        itemCount: lines.length,
        itemBuilder: (context, i) => _CaptionLine(line: lines[lines.length - 1 - i]),
      ),
    );
  }
}

class _CaptionLine extends StatelessWidget {
  const _CaptionLine({required this.line});

  final VoiceCaption line;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final user = line.speaker == VoiceSpeaker.user;
    final who = user ? 'You' : 'PAI';
    final labelColor = user ? p.muted : d.accentText;
    final hud = d.uppercaseLabels;
    final text = line.live
        ? (RegExp(r'[.!?…]$').hasMatch(line.text) ? line.text : '${line.text}…')
        : line.interrupted
        ? '${line.text} —'
        : line.text;
    final align = user ? CrossAxisAlignment.end : CrossAxisAlignment.start;
    return Padding(
      padding: const EdgeInsets.only(bottom: 14),
      child: Semantics(
        label: '$who: ${line.text}',
        excludeSemantics: true,
        child: Column(
          crossAxisAlignment: align,
          children: [
            Text(
              hud ? who.toUpperCase() : who,
              key: Key('voice-caption-label-${user ? 'user' : 'assistant'}'),
              style: hud
                  ? TextStyle(
                      fontFamily: PaiFonts.display,
                      fontSize: 11,
                      fontWeight: FontWeight.w600,
                      letterSpacing: 2.5,
                      color: labelColor,
                    )
                  : TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: labelColor),
            ),
            const SizedBox(height: 3),
            Text(
              text,
              key: Key('voice-caption-${line.speaker.name}-${line.id}'),
              textAlign: user ? TextAlign.right : TextAlign.left,
              style: TextStyle(
                fontSize: user ? 17 : 16,
                height: 1.4,
                fontWeight: user ? FontWeight.w600 : FontWeight.w400,
                letterSpacing: user && !hud ? -0.2 : 0,
                color: line.live ? p.muted : p.strong,
              ),
            ),
          ],
        ),
      ),
    );
  }
}
