import 'package:flutter/material.dart';

import 'pai_tokens.dart';

/// Font families bundled under `assets/fonts` (declared in pubspec.yaml; all SIL OFL).
///
///  * Orbitron      — display: brand, big state labels, numerals
///  * Rajdhani      — HUD labels, headings, buttons (condensed, techy, very legible)
///  * Inter         — body text and form fields
///  * JetBrains Mono — ids, timestamps, logs
abstract final class PaiFonts {
  static const display = 'Orbitron';
  static const hud = 'Rajdhani';
  static const body = 'Inter';
  static const mono = 'JetBrainsMono';
}

abstract final class PaiText {
  /// Material text theme tuned for the HUD look. [color] is the default text colour.
  static TextTheme theme(Color color, {Color? muted}) {
    final m = muted ?? color.withValues(alpha: 0.75);
    TextStyle hud(double size, FontWeight w, {double ls = 0.4, Color? c}) => TextStyle(
      fontFamily: PaiFonts.hud,
      fontSize: size,
      fontWeight: w,
      letterSpacing: ls,
      height: 1.15,
      color: c ?? color,
    );
    TextStyle body(double size, {FontWeight w = FontWeight.w400, Color? c}) =>
        TextStyle(fontFamily: PaiFonts.body, fontSize: size, fontWeight: w, height: 1.4, color: c ?? color);
    return TextTheme(
      displayLarge: const TextStyle(
        fontFamily: PaiFonts.display,
        fontSize: 40,
        fontWeight: FontWeight.w700,
        letterSpacing: 2,
      ).copyWith(color: color),
      displayMedium: const TextStyle(
        fontFamily: PaiFonts.display,
        fontSize: 32,
        fontWeight: FontWeight.w700,
        letterSpacing: 1.6,
      ).copyWith(color: color),
      displaySmall: const TextStyle(
        fontFamily: PaiFonts.display,
        fontSize: 24,
        fontWeight: FontWeight.w600,
        letterSpacing: 1.4,
      ).copyWith(color: color),
      headlineLarge: hud(32, FontWeight.w700, ls: 0.8),
      headlineMedium: hud(26, FontWeight.w700, ls: 0.8),
      headlineSmall: hud(22, FontWeight.w600, ls: 0.8),
      titleLarge: hud(21, FontWeight.w600, ls: 0.9),
      titleMedium: hud(18, FontWeight.w600, ls: 0.7),
      titleSmall: hud(16, FontWeight.w600, ls: 0.7),
      labelLarge: hud(16, FontWeight.w600, ls: 1.0),
      labelMedium: hud(14, FontWeight.w600, ls: 1.1),
      labelSmall: hud(12.5, FontWeight.w600, ls: 1.2, c: m),
      bodyLarge: body(16),
      bodyMedium: body(14.5),
      bodySmall: body(12.5, c: m),
    );
  }

  /// Text theme of the quiet look: Inter everywhere, sentence case, tight tracking on large sizes, generous line
  /// height on body text. [color] is the default text colour, [muted] the secondary one.
  static TextTheme quiet(Color color, {required Color muted}) {
    TextStyle s(double size, FontWeight w, {double ls = 0, double h = 1.3, Color? c}) => TextStyle(
      fontFamily: PaiFonts.body,
      fontSize: size,
      fontWeight: w,
      letterSpacing: ls,
      height: h,
      color: c ?? color,
    );
    return TextTheme(
      displayLarge: s(40, FontWeight.w700, ls: -1.0, h: 1.1),
      displayMedium: s(32, FontWeight.w700, ls: -0.8, h: 1.15),
      displaySmall: s(26, FontWeight.w700, ls: -0.5, h: 1.2),
      headlineLarge: s(28, FontWeight.w700, ls: -0.5, h: 1.2),
      headlineMedium: s(24, FontWeight.w600, ls: -0.4, h: 1.25),
      headlineSmall: s(20, FontWeight.w600, ls: -0.3, h: 1.3),
      titleLarge: s(18, FontWeight.w600, ls: -0.2),
      titleMedium: s(16, FontWeight.w600, ls: -0.1),
      titleSmall: s(14.5, FontWeight.w600),
      labelLarge: s(14, FontWeight.w600, h: 1.2),
      labelMedium: s(13, FontWeight.w500, h: 1.2),
      labelSmall: s(12, FontWeight.w500, ls: 0.1, h: 1.2, c: muted),
      bodyLarge: s(16, FontWeight.w400, h: 1.5),
      bodyMedium: s(14.5, FontWeight.w400, h: 1.45),
      bodySmall: s(13, FontWeight.w400, h: 1.4, c: muted),
    );
  }

  /// Monospace style for ids / timestamps / logs.
  static TextStyle mono({double size = 12, Color? color}) =>
      TextStyle(fontFamily: PaiFonts.mono, fontSize: size, color: color ?? PaiColors.textMid, height: 1.4);
}
