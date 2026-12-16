import 'package:flutter/material.dart';

import '../../appearance/app_look.dart';
import 'pai_design.dart';
import 'pai_tokens.dart';
import 'pai_typography.dart';

/// Brightness- and look-aware colours for things the Material [ColorScheme] has no slot for (muted/faint text,
/// hairlines, code backgrounds, status colours). Every text colour keeps >= 4.5:1 on the look's cards.
///
///     Text('x', style: TextStyle(color: context.pai.muted))
class PaiPalette {
  /// The HUD palette (kept for callers that only know the brightness).
  factory PaiPalette(bool dark) => PaiPalette.hud(dark);

  const PaiPalette._({
    required this.dark,
    required this.strong,
    required this.muted,
    required this.faint,
    required this.line,
    required this.codeBg,
    required this.cyan,
    required this.teal,
    required this.azure,
    required this.green,
    required this.amber,
    required this.red,
  });

  /// The original HUD colours. Dark values are the HUD tokens; light ones are darker for contrast on white.
  factory PaiPalette.hud(bool dark) => PaiPalette._(
    dark: dark,
    strong: dark ? PaiColors.textHigh : PaiColors.lightText,
    muted: dark ? PaiColors.textMid : const Color(0xFF3F5468),
    faint: dark ? PaiColors.textLow : const Color(0xFF51677B),
    line: dark ? PaiColors.line : const Color(0xFFC3D2DF),
    codeBg: dark ? Colors.black.withValues(alpha: 0.28) : const Color(0xFFEDF3F8),
    cyan: dark ? PaiColors.cyan : PaiColors.lightPrimary,
    teal: dark ? PaiColors.teal : const Color(0xFF00796B),
    azure: dark ? PaiColors.azure : const Color(0xFF1F5FD6),
    green: dark ? PaiColors.green : const Color(0xFF137A4B),
    amber: dark ? PaiColors.amber : const Color(0xFF8A5A00),
    red: dark ? PaiColors.red : const Color(0xFFB3261E),
  );

  /// The quiet look's colours ([PaiQuiet]).
  factory PaiPalette.quiet(bool dark) => PaiPalette._(
    dark: dark,
    strong: dark ? PaiQuiet.text : PaiQuiet.lightText,
    muted: dark ? PaiQuiet.textMuted : PaiQuiet.lightTextMuted,
    faint: dark ? PaiQuiet.textFaint : PaiQuiet.lightTextFaint,
    line: dark ? PaiQuiet.line : PaiQuiet.lightLine,
    codeBg: dark ? PaiQuiet.base : PaiQuiet.lightSunken,
    cyan: dark ? PaiQuiet.accentStrong : PaiQuiet.lightAccent, // accent as text: the lighter blue on dark
    teal: dark ? PaiQuiet.teal : PaiQuiet.lightTeal,
    azure: dark ? PaiQuiet.info : PaiQuiet.lightInfo,
    green: dark ? PaiQuiet.success : PaiQuiet.lightSuccess,
    amber: dark ? PaiQuiet.warning : PaiQuiet.lightWarning,
    red: dark ? PaiQuiet.danger : PaiQuiet.lightDanger,
  );

  /// The palette of [look] at [dark].
  factory PaiPalette.of(AppLook look, {required bool dark}) =>
      look.effective == AppLook.hud ? PaiPalette.hud(dark) : PaiPalette.quiet(dark);

  final bool dark;
  final Color strong;
  final Color muted;
  final Color faint;
  final Color line;
  final Color codeBg;

  /// The accent (named after the HUD's cyan; in the quiet look it is the quiet accent).
  final Color cyan;
  final Color teal;
  final Color azure;
  final Color green;
  final Color amber;
  final Color red;

  /// Monospace style (ids, timestamps, logs) in the muted, faint or strong text colour.
  TextStyle mono({double size = 12, bool faint = false, bool strong = false, Color? color}) => PaiText.mono(
    size: size,
    color:
        color ??
        (strong
            ? this.strong
            : faint
            ? this.faint
            : muted),
  );
}

extension PaiContext on BuildContext {
  /// The palette of the current theme's look and brightness.
  PaiPalette get pai {
    final theme = Theme.of(this);
    final design = theme.extension<PaiDesign>();
    final dark = theme.brightness == Brightness.dark;
    return design == null ? PaiPalette.hud(dark) : PaiPalette.of(design.look, dark: dark);
  }

  /// The look-specific design decisions of the current theme (HUD when the theme has none).
  PaiDesign get design => Theme.of(this).extension<PaiDesign>() ?? PaiDesign.hud(Theme.of(this).brightness);
}
