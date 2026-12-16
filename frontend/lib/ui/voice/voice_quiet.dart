part of 'voice_screen.dart';

// The quiet look's voice screen (board PhoneVoice, PAI-FE-011): the state in words over a calm accent orb whose
// rings follow the voice level, what you said once PAI heard it (never the reply, which is spoken), the safety
// line, and Mute / Stop / End. Everything goes through the same controller as the HUD screen.

extension _QuietVoice on _VoiceScreenState {
  Widget _quietBuild(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final speaking = _c.state == VoiceState.speaking;
    final busy = speaking || _c.state == VoiceState.thinking;
    final failed = _c.error != null && !_c.active;
    final labelColor = failed
        ? p.red
        : _c.muted
        ? p.amber
        : d.accentText;
    final heard = _c.userText.trim();
    final level = _c.muted || !_c.active ? 0.0 : _c.level.clamp(0.0, 1.0);
    final shortest = MediaQuery.sizeOf(context).shortestSide;
    // Board Voice (desktop): a full-width bar with a hairline, a 230 px orb and 56 px buttons; PhoneVoice: larger.
    final wide = !paiIsPhone(context);
    final orb = wide ? 230.0 : (shortest * 0.56).clamp(180.0, 260.0);
    final button = wide ? 56.0 : 64.0;

    Widget round({
      required Key key,
      required PaiGlyph glyph,
      required String label,
      required VoidCallback? onPressed,
      Color? fill,
      bool selected = false,
    }) {
      final bg = fill ?? (selected ? p.amber.withValues(alpha: 0.18) : (wide ? d.raised : d.field));
      final fg = fill != null
          ? Colors.white
          : selected
          ? p.amber
          : p.strong;
      return Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          Semantics(
            button: true,
            label: label,
            excludeSemantics: true,
            child: Material(
              color: bg,
              shape: CircleBorder(
                side: wide && fill == null && !selected ? BorderSide(color: d.hairlineStrong) : BorderSide.none,
              ),
              child: InkWell(
                key: key,
                customBorder: const CircleBorder(),
                onTap: onPressed,
                child: SizedBox(
                  width: button,
                  height: button,
                  child: Center(
                    child: PaiIcon(
                      glyph,
                      size: wide ? 20 : 24,
                      color: onPressed == null ? p.faint : fg,
                      strokeWidth: 2,
                    ),
                  ),
                ),
              ),
            ),
          ),
          const SizedBox(height: 8),
          Text(
            label,
            style: TextStyle(fontSize: wide ? 12.5 : 13, color: p.muted),
          ),
        ],
      );
    }

    final duration = PaiMotion.durationOf(context, PaiMotion.quick);
    final orbView = SizedBox(
      width: orb * 1.0,
      height: orb * 1.0,
      child: Stack(
        alignment: Alignment.center,
        children: [
          for (final (scale, alpha) in [(1.0, 0.10), (0.78, 0.16)])
            AnimatedContainer(
              duration: duration,
              width: orb * scale * (0.92 + 0.08 * level),
              height: orb * scale * (0.92 + 0.08 * level),
              decoration: BoxDecoration(
                shape: BoxShape.circle,
                color: (failed ? p.red : d.accent).withValues(alpha: alpha),
              ),
            ),
          Container(
            width: orb * 0.53,
            height: orb * 0.53,
            decoration: BoxDecoration(shape: BoxShape.circle, color: failed ? p.red : d.accent),
            child: Center(
              child: PaiIcon(
                _c.muted ? PaiGlyphs.mic : PaiGlyphs.waveform,
                size: orb * 0.2,
                color: Colors.white,
                strokeWidth: 2.2,
              ),
            ),
          ),
        ],
      ),
    );

    final topBar = Padding(
      padding: const EdgeInsets.fromLTRB(16, 8, 12, 0),
      child: Row(
        children: [
          Material(
            color: d.field,
            shape: wide ? RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)) : const CircleBorder(),
            child: InkWell(
              key: const Key('voice-close'),
              customBorder: wide
                  ? RoundedRectangleBorder(borderRadius: BorderRadius.circular(8))
                  : const CircleBorder(),
              onTap: _end,
              child: SizedBox(
                width: wide ? 32 : 44,
                height: wide ? 32 : 44,
                child: Center(child: PaiIcon(PaiGlyphs.chevronDown, size: 18, color: p.strong)),
              ),
            ),
          ),
          Expanded(
            child: Text(
              'Voice',
              textAlign: TextAlign.center,
              style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
            ),
          ),
          IconButton(
            key: const Key('voice-tuning'),
            tooltip: 'Microphone settings',
            onPressed: _openTuning,
            icon: Icon(Icons.tune, size: 20, color: p.muted),
          ),
          IconButton(
            key: const Key('voice-keyboard'),
            tooltip: 'Type instead',
            onPressed: () => _set(() => _showKeyboard = !_showKeyboard),
            icon: Icon(
              _showKeyboard ? Icons.keyboard_hide_outlined : Icons.keyboard_outlined,
              size: 20,
              color: _showKeyboard ? d.accentText : p.muted,
            ),
          ),
        ],
      ),
    );

    return Scaffold(
      backgroundColor: d.base,
      body: SafeArea(
        child: Column(
          children: [
            if (wide)
              Container(
                height: 52,
                decoration: BoxDecoration(
                  border: Border(bottom: BorderSide(color: d.hairline)),
                ),
                padding: const EdgeInsets.only(right: 4),
                alignment: Alignment.center,
                child: topBar,
              ),
            Expanded(
              child: Center(
                child: ConstrainedBox(
                  constraints: const BoxConstraints(maxWidth: 640),
                  child: Column(
                    children: [
                      if (!wide) topBar,
                      Expanded(
                        child: Column(
                          mainAxisAlignment: wide ? MainAxisAlignment.start : MainAxisAlignment.center,
                          children: [
                            if (wide) const SizedBox(height: 70),
                            GestureDetector(
                              behavior: HitTestBehavior.opaque,
                              onTap: speaking ? _c.interrupt : null,
                              child: orbView,
                            ),
                            SizedBox(height: wide ? 16 : 28),
                            Semantics(
                              liveRegion: true,
                              child: Text(
                                _label,
                                key: const Key('voice-state'),
                                textAlign: TextAlign.center,
                                style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: labelColor),
                              ),
                            ),
                            if (heard.isNotEmpty && !failed)
                              Padding(
                                padding: const EdgeInsets.fromLTRB(28, 12, 28, 0),
                                child: Text(
                                  '“$heard”',
                                  key: const Key('voice-heard'),
                                  textAlign: TextAlign.center,
                                  maxLines: 4,
                                  overflow: TextOverflow.ellipsis,
                                  style: TextStyle(
                                    fontSize: 22,
                                    fontWeight: FontWeight.w700,
                                    height: 1.3,
                                    letterSpacing: -0.4,
                                    color: p.strong,
                                  ),
                                ),
                              ),
                            if (_c.error != null)
                              Padding(
                                padding: const EdgeInsets.fromLTRB(28, 14, 28, 0),
                                child: Text(
                                  _c.error!,
                                  key: const Key('voice-error'),
                                  textAlign: TextAlign.center,
                                  style: TextStyle(fontSize: 14, height: 1.4, color: p.red),
                                ),
                              ),
                          ],
                        ),
                      ),
                      if (_showKeyboard)
                        Padding(
                          padding: const EdgeInsets.fromLTRB(16, 0, 16, 10),
                          child: TextField(
                            key: const Key('voice-typed'),
                            controller: _typed,
                            textInputAction: TextInputAction.send,
                            style: TextStyle(fontSize: 15, color: p.strong),
                            decoration: InputDecoration(
                              isDense: true,
                              hintText: 'Type a message…',
                              filled: true,
                              fillColor: d.field,
                              border: OutlineInputBorder(
                                borderRadius: BorderRadius.circular(20),
                                borderSide: BorderSide.none,
                              ),
                              enabledBorder: OutlineInputBorder(
                                borderRadius: BorderRadius.circular(20),
                                borderSide: BorderSide.none,
                              ),
                              contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 11),
                            ),
                            onSubmitted: (v) {
                              _c.sendText(v);
                              _typed.clear();
                            },
                          ),
                        ),
                      Padding(
                        padding: const EdgeInsets.fromLTRB(32, 0, 32, 16),
                        child: Text(
                          'Anything risky still asks you on screen. PAI never takes a spoken yes for it.',
                          textAlign: TextAlign.center,
                          style: TextStyle(fontSize: 12.5, height: 1.45, color: p.muted),
                        ),
                      ),
                      Padding(
                        padding: const EdgeInsets.fromLTRB(24, 0, 24, 24),
                        child: Row(
                          mainAxisAlignment: MainAxisAlignment.center,
                          children: [
                            round(
                              key: const Key('voice-mute'),
                              glyph: PaiGlyphs.mic,
                              label: _c.muted ? 'Unmute' : 'Mute',
                              selected: _c.muted,
                              onPressed: _c.toggleMute,
                            ),
                            if (busy) ...[
                              const SizedBox(width: 40),
                              round(
                                key: const Key('voice-stop'),
                                glyph: PaiGlyphs.stop,
                                label: 'Stop',
                                onPressed: _c.interrupt,
                              ),
                            ],
                            const SizedBox(width: 40),
                            round(
                              key: const Key('voice-end'),
                              glyph: PaiGlyphs.close,
                              label: 'End',
                              fill: const Color(0xFFDC2626),
                              onPressed: _end,
                            ),
                          ],
                        ),
                      ),
                    ],
                  ),
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
