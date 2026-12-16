import 'dart:ui' show lerpDouble;

import 'package:flutter/material.dart';

import '../../appearance/app_look.dart';
import 'pai_tokens.dart';

/// Colour tokens of the quiet look (design PAI-FE-011), the values of the reviewed mockups: neutral greys in
/// elevation steps (no blue tint), one blue accent, hairlines as translucent black/white so they read on every
/// surface. Contrast of text on [base]/[raised] (dark) and white (light): text >= 15:1, muted >= 6:1, faint >= 4.6:1.
abstract final class PaiQuiet {
  // Dark surfaces, lowest -> highest
  static const sunken = Color(0xFF1C1C1F); // grouped lists, wells
  static const canvas = Color(0xFF161618); // window
  static const base = Color(0xFF161618); // content
  static const sidebar = Color(0xFF1E1E21);
  static const raised = Color(0xFF222226); // cards
  static const overlay = Color(0xFF262629); // menus, dialogs (faint text keeps 4.6:1)
  static const floating = Color(0xFF303035);
  static const line = Color(0x14FFFFFF); // 8 % white
  static const lineStrong = Color(0x26FFFFFF); // 15 % white
  static const selection = Color(0x14FFFFFF); // selected sidebar row
  static const field = Color(0x12FFFFFF); // search fields, chips, hover

  static const text = Color(0xFFF4F4F5);
  static const textMuted = Color(0xFFA6A6AF);
  static const textFaint = Color(0xFF8E8E97);

  static const accent = Color(0xFF2563EB);
  static const accentStrong = Color(0xFF87A9F4); // accent text and icons on dark (55 % accent, 45 % white)
  static const onAccent = Color(0xFFFFFFFF);
  static const teal = Color(0xFF2DD4BF);
  static const info = Color(0xFF60A5FA);
  static const success = Color(0xFF4ADE80);
  static const warning = Color(0xFFFBBF24);
  static const danger = Color(0xFFF87171);

  // Light surfaces
  static const lightCanvas = Color(0xFFFFFFFF);
  static const lightSunken = Color(0xFFF6F6F8);
  static const lightSidebar = Color(0xFFF3F3F6);
  static const lightBase = Color(0xFFFFFFFF);
  static const lightLine = Color(0x17000000); // 9 % black
  static const lightLineStrong = Color(0x26000000);
  static const lightSelection = Color(0x11000000);
  static const lightField = Color(0x0D000000);
  static const lightText = Color(0xFF18181B);
  static const lightTextMuted = Color(0xFF5F5F68);
  static const lightTextFaint = Color(0xFF6E6E77);
  static const lightAccent = Color(0xFF2563EB);
  static const lightAccentStrong = Color(0xFF1D4ED8);
  static const lightTeal = Color(0xFF0F766E);
  static const lightInfo = Color(0xFF1D4ED8);
  static const lightSuccess = Color(0xFF15803D);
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
    required this.accentText,
    required this.sidebar,
    required this.selection,
    required this.field,
    required this.grouped,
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
      accentText: dark ? PaiQuiet.accentStrong : PaiQuiet.lightAccent,
      sidebar: dark ? PaiQuiet.sidebar : PaiQuiet.lightSidebar,
      selection: dark ? PaiQuiet.selection : PaiQuiet.lightSelection,
      field: dark ? PaiQuiet.field : PaiQuiet.lightField,
      grouped: dark ? PaiQuiet.sunken : PaiQuiet.lightSunken,
      brackets: false,
      uppercaseLabels: false,
      ambientBackdrop: false,
      cardRadius: 12,
      controlRadius: 8,
      sheetRadius: 16,
      // The mockups' --shadow: 0 1px 2px + 0 10px 30px.
      cardShadow: const [],
      raisedShadow: dark
          ? const [
              BoxShadow(color: Color(0x66000000), blurRadius: 2, offset: Offset(0, 1)),
              BoxShadow(color: Color(0x59000000), blurRadius: 30, offset: Offset(0, 10)),
            ]
          : const [
              BoxShadow(color: Color(0x0D000000), blurRadius: 2, offset: Offset(0, 1)),
              BoxShadow(color: Color(0x0F000000), blurRadius: 30, offset: Offset(0, 10)),
            ],
      glassBlur: 20,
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
      accentText: dark ? PaiColors.cyan : PaiColors.lightPrimary,
      sidebar: dark ? PaiColors.bg1 : PaiColors.lightSurface,
      selection: (dark ? PaiColors.cyan : PaiColors.lightPrimary).withValues(alpha: 0.12),
      field: dark ? PaiColors.bg0 : const Color(0xFFEDF3F8),
      grouped: dark ? PaiColors.bg2 : PaiColors.lightSurface,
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

  /// The accent as text or an icon on [base] (links, the selected sidebar icon): lighter on dark so it keeps contrast.
  final Color accentText;

  /// Background of the desktop sidebar.
  final Color sidebar;

  /// The selected sidebar row.
  final Color selection;

  /// Search fields, chips and hover tints (translucent, so it reads on any surface).
  final Color field;

  /// Background of a grouped list (rows inside one rounded box).
  final Color grouped;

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
      accentText: c(accentText, other.accentText),
      sidebar: c(sidebar, other.sidebar),
      selection: c(selection, other.selection),
      field: c(field, other.field),
      grouped: c(grouped, other.grouped),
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
