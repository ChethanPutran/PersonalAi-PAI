import 'package:flutter/material.dart';

import 'pai_design.dart';
import 'pai_platform.dart';
import 'pai_tokens.dart';
import 'pai_typography.dart';

/// The Material theme of the quiet look (design PAI-FE-011): layered neutral surfaces, hairline borders, one accent
/// spent on the primary action, focus and live state; secondary actions are neutral. Shapes and colours come from
/// [PaiDesign.quiet] and [PaiQuiet], so widgets that read `context.design` agree with the Material components.
abstract final class PaiQuietTheme {
  /// The quiet theme at [brightness].
  static ThemeData build(Brightness brightness) {
    final d = PaiDesign.quiet(brightness);
    final dark = d.isDark;
    final text = dark ? PaiQuiet.text : PaiQuiet.lightText;
    final muted = dark ? PaiQuiet.textMuted : PaiQuiet.lightTextMuted;
    final faint = dark ? PaiQuiet.textFaint : PaiQuiet.lightTextFaint;
    final accentSoft = Color.alphaBlend(d.accent.withValues(alpha: dark ? 0.16 : 0.10), d.base);
    final floating = dark ? PaiQuiet.floating : PaiQuiet.lightBase;
    final outlineSolid = Color.alphaBlend(d.hairlineStrong, d.base);
    final outlineVariantSolid = Color.alphaBlend(d.hairline, d.base);

    final scheme = ColorScheme(
      brightness: brightness,
      primary: d.accent,
      onPrimary: d.onAccent,
      primaryContainer: accentSoft,
      onPrimaryContainer: dark ? PaiQuiet.accentStrong : PaiQuiet.lightAccentStrong,
      secondary: dark ? PaiQuiet.info : PaiQuiet.lightInfo,
      onSecondary: dark ? const Color(0xFF071A33) : Colors.white,
      secondaryContainer: Color.alphaBlend((dark ? PaiQuiet.info : PaiQuiet.lightInfo).withValues(alpha: 0.14), d.base),
      onSecondaryContainer: dark ? const Color(0xFFBFDBFE) : const Color(0xFF1E3A8A),
      tertiary: dark ? PaiQuiet.teal : PaiQuiet.lightTeal,
      onTertiary: dark ? const Color(0xFF042F2A) : Colors.white,
      error: dark ? PaiQuiet.danger : PaiQuiet.lightDanger,
      onError: dark ? const Color(0xFF3B0A0A) : Colors.white,
      errorContainer: Color.alphaBlend((dark ? PaiQuiet.danger : PaiQuiet.lightDanger).withValues(alpha: 0.14), d.base),
      onErrorContainer: dark ? const Color(0xFFFECACA) : const Color(0xFF7F1D1D),
      surface: d.base,
      onSurface: text,
      onSurfaceVariant: muted,
      surfaceContainerLowest: d.canvas,
      surfaceContainerLow: d.base,
      surfaceContainer: d.raised,
      surfaceContainerHigh: d.overlay,
      surfaceContainerHighest: floating,
      outline: outlineSolid,
      outlineVariant: outlineVariantSolid,
      shadow: Colors.black,
      scrim: Colors.black,
      inverseSurface: dark ? PaiQuiet.lightBase : PaiQuiet.lightText,
      onInverseSurface: dark ? PaiQuiet.lightText : PaiQuiet.text,
      inversePrimary: dark ? PaiQuiet.lightAccent : PaiQuiet.accent,
    );

    final type = PaiText.quiet(text, muted: muted);
    final control = d.controlBorderRadius;
    final card = d.cardBorderRadius;
    final hairline = BorderSide(color: d.hairline);
    final fieldFill = dark ? const Color(0xFF0E1219) : PaiQuiet.lightBase;
    final fieldBorder = OutlineInputBorder(
      borderRadius: BorderRadius.circular(12),
      borderSide: BorderSide(color: outlineVariantSolid),
    );

    ButtonStyle button({required Color? bg, required Color fg, BorderSide? side}) => ButtonStyle(
      minimumSize: const WidgetStatePropertyAll(Size(kMinTouch, kMinTouch)),
      padding: const WidgetStatePropertyAll(EdgeInsets.symmetric(horizontal: 18, vertical: 12)),
      textStyle: WidgetStatePropertyAll(type.labelLarge),
      shape: WidgetStatePropertyAll(RoundedRectangleBorder(borderRadius: control)),
      elevation: const WidgetStatePropertyAll(0),
      backgroundColor: WidgetStateProperty.resolveWith((st) {
        if (st.contains(WidgetState.disabled)) return bg == null ? Colors.transparent : floating;
        return bg ?? Colors.transparent;
      }),
      foregroundColor: WidgetStateProperty.resolveWith(
        (st) => st.contains(WidgetState.disabled) ? faint.withValues(alpha: 0.8) : fg,
      ),
      side: side == null
          ? null
          : WidgetStateProperty.resolveWith(
              (st) => st.contains(WidgetState.disabled)
                  ? BorderSide(color: d.hairline)
                  : st.contains(WidgetState.hovered) || st.contains(WidgetState.focused)
                  ? BorderSide(color: d.hairlineStrong)
                  : side,
            ),
      overlayColor: WidgetStateProperty.resolveWith((st) {
        final base = bg == null ? fg : d.onAccent;
        if (st.contains(WidgetState.pressed)) return base.withValues(alpha: 0.12);
        if (st.contains(WidgetState.hovered) || st.contains(WidgetState.focused)) return base.withValues(alpha: 0.07);
        return null;
      }),
      animationDuration: const Duration(milliseconds: 160),
    );

    return ThemeData(
      useMaterial3: true,
      brightness: brightness,
      colorScheme: scheme,
      extensions: [d],
      scaffoldBackgroundColor: d.canvas,
      canvasColor: d.base,
      cardColor: d.raised,
      dividerColor: d.hairline,
      textTheme: type,
      primaryTextTheme: type,
      fontFamily: PaiFonts.body,
      visualDensity: VisualDensity.standard,
      pageTransitionsTheme: PaiPlatform.pageTransitions,
      materialTapTargetSize: MaterialTapTargetSize.padded,
      splashFactory: InkRipple.splashFactory,
      hoverColor: text.withValues(alpha: 0.04),
      focusColor: d.accent.withValues(alpha: 0.12),
      highlightColor: Colors.transparent,
      dividerTheme: DividerThemeData(color: d.hairline, space: 1, thickness: 1),
      iconTheme: IconThemeData(color: muted, size: 22),
      appBarTheme: AppBarTheme(
        backgroundColor: Colors.transparent,
        surfaceTintColor: Colors.transparent,
        elevation: 0,
        scrolledUnderElevation: 0,
        centerTitle: false,
        foregroundColor: text,
        titleTextStyle: type.headlineSmall,
        iconTheme: IconThemeData(color: text),
        actionsIconTheme: IconThemeData(color: muted),
      ),
      cardTheme: CardThemeData(
        color: d.raised,
        surfaceTintColor: Colors.transparent,
        elevation: 0,
        margin: EdgeInsets.zero,
        shape: RoundedRectangleBorder(borderRadius: card, side: hairline),
      ),
      listTileTheme: ListTileThemeData(
        iconColor: muted,
        textColor: text,
        titleTextStyle: type.titleSmall,
        subtitleTextStyle: type.bodySmall,
        minVerticalPadding: 10,
        horizontalTitleGap: 14,
        shape: RoundedRectangleBorder(borderRadius: control),
        selectedColor: d.accent,
        selectedTileColor: accentSoft,
      ),
      inputDecorationTheme: InputDecorationTheme(
        filled: true,
        fillColor: fieldFill,
        contentPadding: const EdgeInsets.symmetric(horizontal: 14, vertical: 14),
        border: fieldBorder,
        enabledBorder: fieldBorder,
        focusedBorder: fieldBorder.copyWith(borderSide: BorderSide(color: d.accent, width: 1.5)),
        errorBorder: fieldBorder.copyWith(borderSide: BorderSide(color: scheme.error)),
        focusedErrorBorder: fieldBorder.copyWith(borderSide: BorderSide(color: scheme.error, width: 1.5)),
        disabledBorder: fieldBorder.copyWith(borderSide: BorderSide(color: d.hairline)),
        labelStyle: type.bodyMedium?.copyWith(color: muted),
        floatingLabelStyle: type.labelMedium?.copyWith(color: d.accent),
        hintStyle: type.bodyMedium?.copyWith(color: faint),
        helperStyle: type.bodySmall,
        errorStyle: type.bodySmall?.copyWith(color: scheme.error),
        prefixIconColor: muted,
        suffixIconColor: muted,
      ),
      filledButtonTheme: FilledButtonThemeData(
        style: button(bg: d.accent, fg: d.onAccent),
      ),
      elevatedButtonTheme: ElevatedButtonThemeData(
        style: button(bg: d.accent, fg: d.onAccent),
      ),
      outlinedButtonTheme: OutlinedButtonThemeData(
        style: button(
          bg: null,
          fg: text,
          side: BorderSide(color: outlineSolid),
        ),
      ),
      textButtonTheme: TextButtonThemeData(style: button(bg: null, fg: d.accent)),
      iconButtonTheme: IconButtonThemeData(
        style: IconButton.styleFrom(
          minimumSize: const Size(kMinTouch, kMinTouch),
          foregroundColor: muted,
          hoverColor: text.withValues(alpha: 0.06),
          shape: RoundedRectangleBorder(borderRadius: control),
        ),
      ),
      floatingActionButtonTheme: FloatingActionButtonThemeData(
        backgroundColor: d.accent,
        foregroundColor: d.onAccent,
        elevation: 2,
        focusElevation: 3,
        hoverElevation: 4,
        highlightElevation: 2,
        extendedTextStyle: type.labelLarge,
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
      ),
      chipTheme: ChipThemeData(
        backgroundColor: d.raised,
        selectedColor: accentSoft,
        disabledColor: d.base,
        side: BorderSide(color: outlineVariantSolid),
        labelStyle: type.labelMedium?.copyWith(color: text),
        secondaryLabelStyle: type.labelMedium?.copyWith(color: d.accent),
        checkmarkColor: d.accent,
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
        padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 2),
      ),
      dialogTheme: DialogThemeData(
        backgroundColor: d.overlay,
        surfaceTintColor: Colors.transparent,
        elevation: 8,
        titleTextStyle: type.titleLarge,
        contentTextStyle: type.bodyMedium?.copyWith(color: muted),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(d.sheetRadius), side: hairline),
      ),
      bottomSheetTheme: BottomSheetThemeData(
        backgroundColor: d.overlay,
        surfaceTintColor: Colors.transparent,
        modalBackgroundColor: d.overlay,
        showDragHandle: true,
        dragHandleColor: d.hairlineStrong,
        dragHandleSize: const Size(36, 4),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.vertical(top: Radius.circular(d.sheetRadius))),
      ),
      snackBarTheme: SnackBarThemeData(
        behavior: SnackBarBehavior.floating,
        backgroundColor: scheme.inverseSurface,
        contentTextStyle: type.bodyMedium?.copyWith(color: scheme.onInverseSurface),
        actionTextColor: scheme.inversePrimary,
        elevation: 6,
        insetPadding: const EdgeInsets.fromLTRB(16, 0, 16, 16),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
      ),
      navigationBarTheme: NavigationBarThemeData(
        backgroundColor: d.base.withValues(alpha: 0.86),
        surfaceTintColor: Colors.transparent,
        indicatorColor: accentSoft,
        indicatorShape: const StadiumBorder(),
        height: 68,
        elevation: 0,
        iconTheme: WidgetStateProperty.resolveWith(
          (s) => IconThemeData(size: 24, color: s.contains(WidgetState.selected) ? d.accent : muted),
        ),
        labelTextStyle: WidgetStateProperty.resolveWith(
          (s) => type.labelSmall!.copyWith(
            color: s.contains(WidgetState.selected) ? text : muted,
            fontWeight: s.contains(WidgetState.selected) ? FontWeight.w600 : FontWeight.w500,
          ),
        ),
      ),
      navigationRailTheme: NavigationRailThemeData(
        backgroundColor: Colors.transparent,
        indicatorColor: accentSoft,
        indicatorShape: RoundedRectangleBorder(borderRadius: control),
        selectedIconTheme: IconThemeData(color: d.accent, size: 22),
        unselectedIconTheme: IconThemeData(color: muted, size: 22),
        selectedLabelTextStyle: type.labelMedium!.copyWith(color: text, fontWeight: FontWeight.w600),
        unselectedLabelTextStyle: type.labelMedium!.copyWith(color: muted),
        labelType: NavigationRailLabelType.all,
      ),
      drawerTheme: DrawerThemeData(backgroundColor: d.base, surfaceTintColor: Colors.transparent),
      switchTheme: SwitchThemeData(
        thumbColor: WidgetStateProperty.resolveWith(
          (s) => s.contains(WidgetState.selected) ? Colors.white : (dark ? PaiQuiet.textMuted : Colors.white),
        ),
        trackColor: WidgetStateProperty.resolveWith((s) => s.contains(WidgetState.selected) ? d.accent : floating),
        trackOutlineColor: WidgetStateProperty.resolveWith(
          (s) => s.contains(WidgetState.selected) ? Colors.transparent : outlineSolid,
        ),
        thumbIcon: const WidgetStatePropertyAll(null),
      ),
      checkboxTheme: CheckboxThemeData(
        fillColor: WidgetStateProperty.resolveWith(
          (s) => s.contains(WidgetState.selected) ? d.accent : Colors.transparent,
        ),
        checkColor: WidgetStatePropertyAll(d.onAccent),
        side: BorderSide(color: outlineSolid, width: 1.5),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(5)),
      ),
      radioTheme: RadioThemeData(
        fillColor: WidgetStateProperty.resolveWith((s) => s.contains(WidgetState.selected) ? d.accent : muted),
      ),
      progressIndicatorTheme: ProgressIndicatorThemeData(
        color: d.accent,
        linearTrackColor: outlineVariantSolid,
        circularTrackColor: Colors.transparent,
        linearMinHeight: 4,
        borderRadius: BorderRadius.circular(2),
      ),
      sliderTheme: SliderThemeData(
        activeTrackColor: d.accent,
        inactiveTrackColor: outlineVariantSolid,
        thumbColor: d.accent,
        overlayColor: d.accent.withValues(alpha: 0.12),
      ),
      segmentedButtonTheme: SegmentedButtonThemeData(
        style: SegmentedButton.styleFrom(
          textStyle: type.labelMedium,
          side: BorderSide(color: outlineVariantSolid),
          foregroundColor: muted,
          selectedBackgroundColor: accentSoft,
          selectedForegroundColor: text,
          shape: RoundedRectangleBorder(borderRadius: control),
        ),
      ),
      tooltipTheme: TooltipThemeData(
        decoration: BoxDecoration(color: scheme.inverseSurface, borderRadius: BorderRadius.circular(8)),
        textStyle: type.bodySmall?.copyWith(color: scheme.onInverseSurface),
        waitDuration: const Duration(milliseconds: 400),
      ),
      popupMenuTheme: PopupMenuThemeData(
        color: d.overlay,
        surfaceTintColor: Colors.transparent,
        elevation: 8,
        textStyle: type.bodyMedium,
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12), side: hairline),
      ),
      menuTheme: MenuThemeData(
        style: MenuStyle(
          backgroundColor: WidgetStatePropertyAll(d.overlay),
          surfaceTintColor: const WidgetStatePropertyAll(Colors.transparent),
          shape: WidgetStatePropertyAll(
            RoundedRectangleBorder(borderRadius: BorderRadius.circular(12), side: hairline),
          ),
        ),
      ),
      dropdownMenuTheme: DropdownMenuThemeData(textStyle: type.bodyMedium),
      tabBarTheme: TabBarThemeData(
        labelColor: text,
        unselectedLabelColor: muted,
        labelStyle: type.labelLarge,
        unselectedLabelStyle: type.labelLarge?.copyWith(fontWeight: FontWeight.w500),
        indicatorColor: d.accent,
        indicatorSize: TabBarIndicatorSize.label,
        dividerColor: d.hairline,
        overlayColor: WidgetStatePropertyAll(text.withValues(alpha: 0.04)),
      ),
      expansionTileTheme: ExpansionTileThemeData(
        iconColor: muted,
        collapsedIconColor: muted,
        shape: const Border(),
        collapsedShape: const Border(),
      ),
      badgeTheme: BadgeThemeData(backgroundColor: d.accent, textColor: d.onAccent),
    );
  }
}
