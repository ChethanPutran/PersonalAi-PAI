import 'package:flutter/material.dart';

import '../../theme/theme.dart';
import 'pai_glyphs.dart';
import 'pai_icons.dart';

/// The building blocks of the quiet look's screens (design PAI-FE-011, the reviewed mockups): a coloured icon tile,
/// a grouped list of rows with inset hairlines, section and page headers, status labels. Sizes are the mockups':
/// rows 14 px / 11 px padding, 28 px tiles, titles 14 px, secondary text 12.5 px. In the HUD look they read
/// `context.design`, so they draw in its colours and shapes.

/// Whether the screen is phone-sized: the mockups' phone boards use slightly larger text and rounder boxes.
bool paiIsPhone(BuildContext context) => MediaQuery.sizeOf(context).width < PaiBreakpoints.tablet;

/// Tile colours of the mockups, one per kind of thing (folder blue, documents orange ...).
abstract final class PaiTileColors {
  static const blue = Color(0xFF2563EB);
  static const orange = Color(0xFFEA580C);
  static const teal = Color(0xFF0D9488);
  static const pink = Color(0xFFDB2777);
  static const purple = Color(0xFF7C3AED);
  static const green = Color(0xFF16A34A);
  static const amber = Color(0xFFB45309);
  static const grey = Color(0xFF71717A);
  static const red = Color(0xFFDC2626);
  static const indigo = Color(0xFF4F46E5);
  static const cyan = Color(0xFF0891B2);
}

/// A rounded square in [color] with a white line icon: the mockups' `.tile` (28 px, radius 7, icon 16 px).
class PaiTile extends StatelessWidget {
  const PaiTile(this.glyph, {super.key, required this.color, this.size = 28});
  final PaiGlyph glyph;
  final Color color;
  final double size;

  @override
  Widget build(BuildContext context) {
    return Container(
      width: size,
      height: size,
      alignment: Alignment.center,
      decoration: BoxDecoration(color: color, borderRadius: BorderRadius.circular(size / 4)),
      child: PaiIcon(glyph, size: size * 0.57, color: Colors.white, strokeWidth: 2),
    );
  }
}

/// Rows in one rounded box on the grouped background, separated by hairlines that start after the leading tile.
class PaiGroup extends StatelessWidget {
  const PaiGroup({super.key, required this.children, this.dividerIndent = 54, this.background});
  final List<Widget> children;

  /// Where the hairline between rows starts (54 = after a 28 px tile and its gaps); 0 = full width.
  final double dividerIndent;

  /// Box colour; default the grouped background.
  final Color? background;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    return Container(
      clipBehavior: Clip.antiAlias,
      decoration: BoxDecoration(
        color: background ?? d.grouped,
        borderRadius: d.brackets ? d.cardBorderRadius : BorderRadius.circular(paiIsPhone(context) ? 14 : 12),
        border: Border.all(color: d.hairline),
      ),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          for (var i = 0; i < children.length; i++) ...[
            if (i > 0)
              Container(
                height: 1,
                margin: EdgeInsets.only(left: dividerIndent),
                color: d.hairline,
              ),
            children[i],
          ],
        ],
      ),
    );
  }
}

/// One row of a [PaiGroup]: optional [leading] (usually a [PaiTile]), a title and a secondary line, an optional
/// [trailing] widget and a chevron when it opens something. [tint] washes the row in a colour (needs-you rows).
class PaiRow extends StatelessWidget {
  const PaiRow({
    super.key,
    required this.title,
    this.subtitle,
    this.leading,
    this.trailing,
    this.onTap,
    this.chevron,
    this.tint,
    this.strong = false,
    this.selected = false,
    this.semanticLabel,
    this.subtitleColor,
    this.below,
    this.subtitleLines = 1,
  });

  /// How many lines [subtitle] may wrap to (a settings explanation) before it is cut.
  final int subtitleLines;

  /// Drawn under the title instead of a text [subtitle] (a progress bar on the phone's Running now).
  final Widget? below;

  final String title;
  final String? subtitle;

  /// Colour of [subtitle] when it is a state ("Paused" in amber); default muted.
  final Color? subtitleColor;
  final Widget? leading;
  final Widget? trailing;
  final VoidCallback? onTap;

  /// Show the disclosure chevron; default: when the row opens something ([onTap] set).
  final bool? chevron;

  /// A colour the row is washed in (9 %).
  final Color? tint;

  /// Title in semibold (things that need attention).
  final bool strong;

  /// Selected (list beside a detail pane): drawn in the selection colour.
  final bool selected;
  final String? semanticLabel;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final showChevron = chevron ?? onTap != null;
    final phone = paiIsPhone(context);
    final row = Padding(
      padding: EdgeInsets.symmetric(horizontal: 14, vertical: phone ? 12 : 11),
      child: Row(
        children: [
          if (leading != null) ...[leading!, const SizedBox(width: 12)],
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              mainAxisSize: MainAxisSize.min,
              children: [
                Text(
                  title,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    fontSize: phone ? 15 : 14,
                    height: 1.21,
                    fontWeight: strong ? FontWeight.w600 : FontWeight.w500,
                    color: p.strong,
                  ),
                ),
                if (below != null) Padding(padding: const EdgeInsets.only(top: 6, bottom: 2), child: below),
                if (subtitle != null)
                  Text(
                    subtitle!,
                    maxLines: subtitleLines,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: phone ? 13 : 12.5, height: 1.21, color: subtitleColor ?? p.muted),
                  ),
              ],
            ),
          ),
          if (trailing != null) ...[const SizedBox(width: 12), trailing!],
          if (showChevron) ...[const SizedBox(width: 12), PaiIcon(PaiGlyphs.chevronRight, size: 14, color: p.faint)],
        ],
      ),
    );
    final bg = selected ? d.selection : tint?.withValues(alpha: 0.09);
    return Semantics(
      button: onTap != null,
      selected: selected,
      label: semanticLabel,
      child: Material(
        color: bg ?? Colors.transparent,
        child: InkWell(onTap: onTap, hoverColor: d.field, child: row),
      ),
    );
  }
}

/// A section title with an optional link at the right ("Running now ... See all"): 15 px semibold (18 px on phones).
class PaiSectionHeader extends StatelessWidget {
  const PaiSectionHeader(this.title, {super.key, this.action, this.onAction});
  final String title;
  final String? action;
  final VoidCallback? onAction;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    return Row(
      crossAxisAlignment: CrossAxisAlignment.baseline,
      textBaseline: TextBaseline.alphabetic,
      children: [
        Expanded(
          child: Semantics(
            header: true,
            child: Text(
              d.label(title),
              style: TextStyle(
                fontSize: phone ? 18 : 15,
                fontWeight: FontWeight.w600,
                letterSpacing: phone ? -0.27 : 0,
                color: context.pai.strong,
                height: 1.3,
              ),
            ),
          ),
        ),
        if (action != null) PaiLink(action!, onTap: onAction, size: phone ? 14 : 13),
      ],
    );
  }
}

/// Text in the accent colour that does something (13 px medium), with a hover/press tint and a 44 px tap area.
class PaiLink extends StatelessWidget {
  const PaiLink(this.label, {super.key, this.onTap, this.size = 13});
  final String label;
  final VoidCallback? onTap;
  final double size;

  @override
  Widget build(BuildContext context) {
    return Semantics(
      button: true,
      child: InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(6),
        child: ConstrainedBox(
          // 32 on phones: a section link sits on its header's text line; 44 would push the section down.
          constraints: BoxConstraints(minHeight: paiIsPhone(context) ? 32 : 20),
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 4),
            child: Center(
              widthFactor: 1,
              child: Text(
                label,
                style: TextStyle(fontSize: size, fontWeight: FontWeight.w500, color: context.design.accentText),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// The desktop page header: a 52 px bar with the page title (15 px semibold) and [actions] at the right, over a
/// hairline. Phones use [PaiLargeTitle] instead.
class PaiPageHeader extends StatelessWidget {
  const PaiPageHeader({super.key, required this.title, this.actions = const [], this.leading});
  final String title;
  final List<Widget> actions;
  final Widget? leading;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    return Container(
      height: 52,
      padding: const EdgeInsets.only(left: 28, right: 20),
      decoration: BoxDecoration(
        border: Border(bottom: BorderSide(color: d.hairline)),
      ),
      child: Row(
        children: [
          if (leading != null) ...[leading!, const SizedBox(width: 8)],
          Expanded(
            child: Semantics(
              header: true,
              child: Text(
                d.label(title),
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: context.pai.strong),
              ),
            ),
          ),
          for (final a in actions) ...[const SizedBox(width: 10), a],
        ],
      ),
    );
  }
}

/// A phone screen's large title (32 px bold) with an optional line under it and a widget at the right.
class PaiLargeTitle extends StatelessWidget {
  const PaiLargeTitle(this.title, {super.key, this.subtitle, this.trailing});
  final String title;
  final String? subtitle;
  final Widget? trailing;

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    return Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Semantics(
                header: true,
                child: Text(
                  context.design.label(title),
                  style: TextStyle(
                    fontSize: 32,
                    fontWeight: FontWeight.w700,
                    letterSpacing: -0.9,
                    height: 1.15,
                    color: p.strong,
                  ),
                ),
              ),
              if (subtitle != null) ...[
                const SizedBox(height: 4),
                Text(subtitle!, style: TextStyle(fontSize: 15, color: p.muted, height: 1.35)),
              ],
            ],
          ),
        ),
        if (trailing != null) ...[const SizedBox(width: 12), trailing!],
      ],
    );
  }
}

/// A coloured status: an optional dot and a label (12.5 px medium), e.g. "Online", "Paused".
class PaiStatus extends StatelessWidget {
  const PaiStatus(this.label, {super.key, required this.color, this.dot = false});
  final String label;
  final Color color;
  final bool dot;

  @override
  Widget build(BuildContext context) {
    return Row(
      mainAxisSize: MainAxisSize.min,
      children: [
        if (dot) ...[
          Container(
            width: 7,
            height: 7,
            decoration: BoxDecoration(color: color, shape: BoxShape.circle),
          ),
          const SizedBox(width: 6),
        ],
        Text(
          label,
          style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w500, color: color),
        ),
      ],
    );
  }
}

/// A thin progress bar (4 px, 72 px wide by default) in the accent colour.
class PaiMiniProgress extends StatelessWidget {
  const PaiMiniProgress({super.key, required this.value, this.width = 72});
  final double value;
  final double width;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    return Semantics(
      value: '${(value * 100).round()}%',
      child: Container(
        width: width,
        height: 4,
        clipBehavior: Clip.antiAlias,
        decoration: BoxDecoration(color: d.hairline, borderRadius: BorderRadius.circular(2)),
        alignment: Alignment.centerLeft,
        child: FractionallySizedBox(
          widthFactor: value.clamp(0, 1).toDouble(),
          heightFactor: 1,
          child: DecoratedBox(
            decoration: BoxDecoration(color: d.accent, borderRadius: BorderRadius.circular(2)),
          ),
        ),
      ),
    );
  }
}

/// A small rounded button: [filled] in the accent ("Review", "New request") or on the field tint ("Any device").
/// 28 to 34 px high like the mockups; on phones its tap area is at least 44 px.
class PaiPillButton extends StatelessWidget {
  const PaiPillButton({
    super.key,
    required this.label,
    required this.onPressed,
    this.glyph,
    this.trailingGlyph,
    this.filled = true,
    this.height = 30,
    this.radius,
    this.expand = false,
    this.outlined = false,
    this.plain = false,
  });

  final String label;
  final VoidCallback? onPressed;
  final PaiGlyph? glyph;
  final PaiGlyph? trailingGlyph;
  final bool filled;
  final double height;

  /// Corner radius; default: fully round.
  final double? radius;

  /// Fill the available width (form buttons side by side).
  final bool expand;

  /// A white button with a hairline border (Cancel next to a filled Start), instead of the grey field.
  final bool outlined;

  /// No background until hovered (a toolbar link such as Home's "Saved prompts"); with [filled] false.
  final bool plain;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final fg = filled ? d.onAccent : (outlined ? context.pai.strong : context.pai.muted);
    final r = BorderRadius.circular(radius ?? height / 2);
    return Semantics(
      button: true,
      enabled: onPressed != null,
      child: ConstrainedBox(
        constraints: BoxConstraints(minHeight: paiIsPhone(context) ? 44 : 0),
        child: Center(
          widthFactor: expand ? null : 1,
          heightFactor: 1,
          child: Material(
            color: filled ? d.accent : (outlined ? d.raised : (plain ? Colors.transparent : d.field)),
            shape: RoundedRectangleBorder(
              borderRadius: r,
              side: outlined && !filled ? BorderSide(color: d.hairlineStrong) : BorderSide.none,
            ),
            child: InkWell(
              onTap: onPressed,
              borderRadius: r,
              child: Container(
                height: height,
                width: expand ? double.infinity : null,
                padding: EdgeInsets.symmetric(horizontal: height > 30 ? 14 : 12),
                child: Row(
                  mainAxisSize: expand ? MainAxisSize.max : MainAxisSize.min,
                  mainAxisAlignment: MainAxisAlignment.center,
                  children: [
                    if (glyph != null) ...[
                      PaiIcon(glyph!, size: 15, color: fg, strokeWidth: filled ? 2.2 : 1.75),
                      const SizedBox(width: 6),
                    ],
                    Text(
                      label,
                      style: TextStyle(
                        fontSize: height > 30 ? 13.5 : (filled ? 12.5 : 13),
                        fontWeight: filled ? FontWeight.w600 : FontWeight.w500,
                        color: fg,
                      ),
                    ),
                    if (trailingGlyph != null) ...[
                      const SizedBox(width: 6),
                      PaiIcon(trailingGlyph!, size: 13, color: fg),
                    ],
                  ],
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// A round or rounded icon-only button (32 px; 36 px on phones) with a tooltip, like the mockups' toolbar buttons;
/// on phones its tap area is at least 44 px.
class PaiIconButton extends StatelessWidget {
  const PaiIconButton({
    super.key,
    required this.glyph,
    required this.tooltip,
    required this.onPressed,
    this.size = 32,
    this.filled = false,
    this.round = true,
    this.iconSize = 18,
  });

  final PaiGlyph glyph;
  final String tooltip;
  final VoidCallback? onPressed;
  final double size;
  final bool filled;
  final bool round;
  final double iconSize;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final r = BorderRadius.circular(round ? size / 2 : 8);
    return Tooltip(
      message: tooltip,
      child: Semantics(
        button: true,
        label: tooltip,
        enabled: onPressed != null,
        child: ConstrainedBox(
          constraints: paiIsPhone(context) ? const BoxConstraints(minWidth: 44, minHeight: 44) : const BoxConstraints(),
          child: Center(
            widthFactor: 1,
            heightFactor: 1,
            child: Material(
              color: filled ? d.accent : Colors.transparent,
              borderRadius: r,
              child: InkWell(
                onTap: onPressed,
                borderRadius: r,
                hoverColor: d.field,
                child: SizedBox.square(
                  dimension: size,
                  child: Center(
                    child: PaiIcon(
                      glyph,
                      size: iconSize,
                      color: filled ? d.onAccent : context.pai.muted,
                      strokeWidth: filled ? 2.2 : 1.75,
                    ),
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// A round avatar with initials ("YO"), used for the account.
class PaiAvatar extends StatelessWidget {
  const PaiAvatar(this.initials, {super.key, this.size = 28, this.color = PaiTileColors.purple});
  final String initials;
  final double size;
  final Color color;

  @override
  Widget build(BuildContext context) {
    return Container(
      width: size,
      height: size,
      alignment: Alignment.center,
      decoration: BoxDecoration(color: color, shape: BoxShape.circle),
      child: Text(
        initials,
        style: TextStyle(color: Colors.white, fontSize: size * 0.43, fontWeight: FontWeight.w600),
      ),
    );
  }
}

/// An on/off switch like the mockups' (38 x 22 on desktop, 51 x 31 on phones): the accent when on, a field tint when
/// off, the knob sliding between. [onChanged] null shows it disabled.
class PaiSwitch extends StatelessWidget {
  const PaiSwitch({super.key, required this.value, required this.onChanged, this.label});
  final bool value;
  final ValueChanged<bool>? onChanged;

  /// What the switch controls, for screen readers.
  final String? label;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    final w = phone ? 51.0 : 38.0;
    final h = phone ? 31.0 : 22.0;
    final knob = h - 4;
    final enabled = onChanged != null;
    final duration = PaiMotion.durationOf(context, PaiMotion.quick);
    return Semantics(
      toggled: value,
      enabled: enabled,
      label: label,
      child: GestureDetector(
        onTap: enabled ? () => onChanged!(!value) : null,
        child: ConstrainedBox(
          constraints: BoxConstraints(minHeight: phone ? 44 : 0),
          child: Center(
            widthFactor: 1,
            heightFactor: 1,
            child: Opacity(
              opacity: enabled ? 1 : 0.5,
              child: AnimatedContainer(
                duration: duration,
                width: w,
                height: h,
                padding: const EdgeInsets.all(2),
                decoration: BoxDecoration(
                  color: value ? d.accent : d.hairlineStrong,
                  borderRadius: BorderRadius.circular(h / 2),
                ),
                child: AnimatedAlign(
                  duration: duration,
                  curve: Curves.easeOut,
                  alignment: value ? Alignment.centerRight : Alignment.centerLeft,
                  child: Container(
                    width: knob,
                    height: knob,
                    decoration: BoxDecoration(
                      color: Colors.white,
                      shape: BoxShape.circle,
                      boxShadow: [
                        BoxShadow(
                          color: Colors.black.withValues(alpha: 0.2),
                          blurRadius: 2,
                          offset: const Offset(0, 1),
                        ),
                      ],
                    ),
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// A macOS-style segmented control: a field-coloured track with the chosen segment raised.
/// [expand] stretches the segments to fill the width (forms); otherwise they hug their labels (toolbars).
class PaiSegments<T> extends StatelessWidget {
  const PaiSegments({
    super.key,
    required this.items,
    required this.value,
    required this.onChanged,
    this.expand = false,
  });

  /// Value, label and an optional key for each segment.
  final List<(T, String, Key?)> items;
  final T value;
  final ValueChanged<T> onChanged;
  final bool expand;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    Widget part((T, String, Key?) item) {
      final (v, label, key) = item;
      final on = v == value;
      final child = Semantics(
        button: true,
        selected: on,
        child: InkWell(
          key: key,
          borderRadius: BorderRadius.circular(6),
          onTap: () => onChanged(v),
          child: Container(
            alignment: expand ? Alignment.center : null,
            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 5),
            decoration: BoxDecoration(
              color: on ? d.raised : Colors.transparent,
              borderRadius: BorderRadius.circular(6),
              boxShadow: on
                  ? [BoxShadow(color: Colors.black.withValues(alpha: d.isDark ? 0.3 : 0.08), blurRadius: 2)]
                  : null,
            ),
            child: Text(
              label,
              style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: on ? p.strong : p.muted),
            ),
          ),
        ),
      );
      return expand ? Expanded(child: child) : child;
    }

    return Container(
      padding: const EdgeInsets.all(2),
      decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(8)),
      child: Row(
        mainAxisSize: expand ? MainAxisSize.max : MainAxisSize.min,
        children: [for (final i in items) part(i)],
      ),
    );
  }
}
