import 'dart:ui' show lerpDouble;

import 'package:flutter/material.dart';

import '../../appearance/app_look.dart';
import 'pai_tokens.dart';

/// Colour tokens of the quiet look (design PAI-FE-011): neutral blue-graphite surfaces in elevation steps, one cyan
/// accent, softer semantic colours. Contrast of text on [base]/[raised] (dark) and white (light): text >= 14:1,
/// muted >= 7:1, faint >= 4.6:1.
abstract final class PaiQuiet {
  // Dark surfaces, lowest -> highest
  static const sunken = Color(0xFF080A0F);
  static const canvas = Color(0xFF0B0E14);
  static const base = Color(0xFF11151D);
  static const raised = Color(0xFF171C26);
  static const overlay = Color(0xFF1E2430);
  static const floating = Color(0xFF262D3B);

  static const line = Color(0x17FFFFFF); // 9 % white
  static const lineStrong = Color(0x29FFFFFF); // 16 % white

  static const text = Color(0xFFE8ECF2);
  static const textMuted = Color(0xFFA5AEBD);
  static const textFaint = Color(0xFF828C9D);

  static const accent = Color(0xFF22D3EE);
  static const accentStrong = Color(0xFF67E8F9);
  static const onAccent = Color(0xFF03252D);
  static const teal = Color(0xFF2DD4BF);
  static const info = Color(0xFF60A5FA);
  static const success = Color(0xFF34D399);
  static const warning = Color(0xFFFBBF24);
  static const danger = Color(0xFFF87171);

  // Light surfaces
  static const lightCanvas = Color(0xFFF4F6F9);
  static const lightSunken = Color(0xFFECEFF4);
  static const lightBase = Color(0xFFFFFFFF);
  static const lightLine = Color(0xFFE2E7EE);
  static const lightLineStrong = Color(0xFFCBD3DE);

  static const lightText = Color(0xFF0F172A);
  static const lightTextMuted = Color(0xFF475569);
  static const lightTextFaint = Color(0xFF5B6878);

  static const lightAccent = Color(0xFF0E7490);
  static const lightAccentStrong = Color(0xFF155E75);
  static const lightTeal = Color(0xFF0F766E);
  static const lightInfo = Color(0xFF1D4ED8);
  static const lightSuccess = Color(0xFF047857);
  static const lightWarning = Color(0xFFB45309);
  static const lightDanger = Color(0xFFB91C1C);
}

/// The look-specific design decisions the shared widgets read (`context.design`): surfaces, hairlines, shape,
/// shadows and whether HUD decoration (corner brackets, uppercase labels, the animated grid) is drawn.
///
/// Widgets never branch on the look by name; they read these values, so a third look is one more factory.
@immutable
class PaiDesign extends ThemeExtension<PaiDesign> {
  /// Creates a design; use [PaiDesign.quiet] or [PaiDesign.hud].
  const PaiDesign({
    required this.look,
    required this.brightness,
    required this.canvas,
    required this.base,
    required this.raised,
    required this.overlay,
    required this.sunken,
    required this.hairline,
    required this.hairlineStrong,
    required this.accent,
    required this.onAccent,
    required this.brackets,
    required this.uppercaseLabels,
    required this.ambientBackdrop,
    required this.cardRadius,
    required this.controlRadius,
    required this.sheetRadius,
    required this.cardShadow,
    required this.raisedShadow,
    required this.glassBlur,
  });

  /// The quiet look at [brightness].
  factory PaiDesign.quiet(Brightness brightness) {
    final dark = brightness == Brightness.dark;
    return PaiDesign(
      look: AppLook.quiet,
      brightness: brightness,
      canvas: dark ? PaiQuiet.canvas : PaiQuiet.lightCanvas,
      base: dark ? PaiQuiet.base : PaiQuiet.lightBase,
      raised: dark ? PaiQuiet.raised : PaiQuiet.lightBase,
      overlay: dark ? PaiQuiet.overlay : PaiQuiet.lightBase,
      sunken: dark ? PaiQuiet.sunken : PaiQuiet.lightSunken,
      hairline: dark ? PaiQuiet.line : PaiQuiet.lightLine,
      hairlineStrong: dark ? PaiQuiet.lineStrong : PaiQuiet.lightLineStrong,
      accent: dark ? PaiQuiet.accent : PaiQuiet.lightAccent,
      onAccent: dark ? PaiQuiet.onAccent : Colors.white,
      brackets: false,
      uppercaseLabels: false,
      ambientBackdrop: false,
      cardRadius: 14,
      controlRadius: 10,
      sheetRadius: 20,
      cardShadow: dark
          ? const [BoxShadow(color: Color(0x33000000), blurRadius: 2, offset: Offset(0, 1))]
          : const [
              BoxShadow(color: Color(0x0A0F172A), blurRadius: 2, offset: Offset(0, 1)),
              BoxShadow(color: Color(0x0D0F172A), blurRadius: 12, offset: Offset(0, 4)),
            ],
      raisedShadow: dark
          ? const [BoxShadow(color: Color(0x66000000), blurRadius: 24, offset: Offset(0, 10), spreadRadius: -6)]
          : const [BoxShadow(color: Color(0x1F0F172A), blurRadius: 24, offset: Offset(0, 10), spreadRadius: -6)],
      glassBlur: 18,
    );
  }

  /// The original HUD look at [brightness] (its values are the existing HUD tokens).
  factory PaiDesign.hud(Brightness brightness) {
    final dark = brightness == Brightness.dark;
    return PaiDesign(
      look: AppLook.hud,
      brightness: brightness,
      canvas: dark ? PaiColors.bg0 : PaiColors.lightBg,
      base: dark ? PaiColors.bg1 : PaiColors.lightSurface,
      raised: dark ? PaiColors.bg2 : PaiColors.lightSurface,
      overlay: dark ? PaiColors.bg3 : PaiColors.lightSurface,
      sunken: dark ? PaiColors.bg0 : const Color(0xFFEDF3F8),
      hairline: dark ? PaiColors.border : const Color(0xFFC3D2DF),
      hairlineStrong: dark ? PaiColors.borderStrong : const Color(0xFF6B8299),
      accent: dark ? PaiColors.cyan : PaiColors.lightPrimary,
      onAccent: dark ? const Color(0xFF00222A) : Colors.white,
      brackets: true,
      uppercaseLabels: true,
      ambientBackdrop: true,
      cardRadius: PaiRadii.md,
      controlRadius: PaiRadii.md,
      sheetRadius: PaiRadii.lg,
      cardShadow: const [],
      raisedShadow: const [],
      glassBlur: 10,
    );
  }

  /// The design of [look] at [brightness].
  factory PaiDesign.of(AppLook look, Brightness brightness) =>
      look.effective == AppLook.hud ? PaiDesign.hud(brightness) : PaiDesign.quiet(brightness);

  final AppLook look;
  final Brightness brightness;

  /// Behind everything (scaffold).
  final Color canvas;

  /// Large surfaces (pages, panels in a list).
  final Color base;

  /// Cards and controls standing on [base].
  final Color raised;

  /// Menus, popovers, dialogs.
  final Color overlay;

  /// Wells: code, inputs on cards.
  final Color sunken;

  /// Quiet border of cards and dividers; [hairlineStrong] for hover and focus.
  final Color hairline;
  final Color hairlineStrong;

  /// The one accent, and text/icons drawn on it.
  final Color accent;
  final Color onAccent;

  /// HUD corner brackets on panels.
  final bool brackets;

  /// Uppercase, tracked titles and labels (HUD) or sentence case (quiet).
  final bool uppercaseLabels;

  /// The animated grid backdrop (HUD) or a still gradient.
  final bool ambientBackdrop;

  final double cardRadius;
  final double controlRadius;
  final double sheetRadius;

  /// Resting shadow of a card and the shadow of something lifted (hovered card, menu, sheet).
  final List<BoxShadow> cardShadow;
  final List<BoxShadow> raisedShadow;

  /// Backdrop blur (sigma) of glass surfaces: navigation bar, composer, sheets.
  final double glassBlur;

  bool get isDark => brightness == Brightness.dark;

  /// [text] in the look's label case.
  String label(String text) => uppercaseLabels ? text.toUpperCase() : text;

  BorderRadius get cardBorderRadius => BorderRadius.circular(cardRadius);
  BorderRadius get controlBorderRadius => BorderRadius.circular(controlRadius);

  @override
  PaiDesign copyWith({AppLook? look}) => look == null ? this : PaiDesign.of(look, brightness);

  @override
  PaiDesign lerp(ThemeExtension<PaiDesign>? other, double t) {
    if (other is! PaiDesign) return this;
    final pick = t < 0.5 ? this : other;
    Color c(Color a, Color b) => Color.lerp(a, b, t)!;
    double d(double a, double b) => lerpDouble(a, b, t)!;
    return PaiDesign(
      look: pick.look,
      brightness: pick.brightness,
      canvas: c(canvas, other.canvas),
      base: c(base, other.base),
      raised: c(raised, other.raised),
      overlay: c(overlay, other.overlay),
      sunken: c(sunken, other.sunken),
      hairline: c(hairline, other.hairline),
      hairlineStrong: c(hairlineStrong, other.hairlineStrong),
      accent: c(accent, other.accent),
      onAccent: c(onAccent, other.onAccent),
      brackets: pick.brackets,
      uppercaseLabels: pick.uppercaseLabels,
      ambientBackdrop: pick.ambientBackdrop,
      cardRadius: d(cardRadius, other.cardRadius),
      controlRadius: d(controlRadius, other.controlRadius),
      sheetRadius: d(sheetRadius, other.sheetRadius),
      cardShadow: BoxShadow.lerpList(cardShadow, other.cardShadow, t) ?? pick.cardShadow,
      raisedShadow: BoxShadow.lerpList(raisedShadow, other.raisedShadow, t) ?? pick.raisedShadow,
      glassBlur: d(glassBlur, other.glassBlur),
    );
  }
}
