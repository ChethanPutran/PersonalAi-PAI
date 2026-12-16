import 'dart:ui' show ImageFilter;

import 'package:flutter/material.dart';

import '../../theme/theme.dart';
import 'hud_background.dart';

/// The basic container: a card with an optional title strip. In the HUD look it is dark glass with a hairline cyan
/// border and corner brackets; in the quiet look a raised surface with a neutral hairline and a soft shadow, the
/// accent only when [selected] (both from `context.design`). Use [blur] sparingly (it is expensive in long lists).
class HudPanel extends StatelessWidget {
  const HudPanel({
    super.key,
    required this.child,
    this.title,
    this.leadingIcon,
    this.trailing,
    this.padding = const EdgeInsets.all(PaiSpacing.lg),
    this.accent,
    this.blur = false,
    this.brackets = true,
    this.selected = false,
    this.onTap,
    this.semanticLabel,
  });

  final Widget child;
  final String? title;
  final IconData? leadingIcon;
  final Widget? trailing;
  final EdgeInsetsGeometry padding;
  final Color? accent;
  final bool blur;
  final bool brackets;
  final bool selected;
  final VoidCallback? onTap;
  final String? semanticLabel;

  @override
  Widget build(BuildContext context) {
    final design = context.design;
    if (!design.brackets) return _quiet(context, design);
    final scheme = Theme.of(context).colorScheme;
    final dark = Theme.of(context).brightness == Brightness.dark;
    final color = accent ?? scheme.primary;
    final borderColor = selected ? color.withValues(alpha: 0.85) : color.withValues(alpha: dark ? 0.28 : 0.35);

    Widget body = Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (title != null) _TitleStrip(title: title!, icon: leadingIcon, trailing: trailing, color: color),
        Padding(padding: padding, child: child),
      ],
    );

    Widget panel = DecoratedBox(
      decoration: BoxDecoration(
        borderRadius: PaiRadii.panel,
        border: Border.all(color: borderColor),
        gradient: LinearGradient(
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
          colors: dark
              ? [PaiColors.bg2.withValues(alpha: 0.88), PaiColors.bg1.withValues(alpha: 0.78)]
              : [scheme.surfaceContainer, scheme.surfaceContainerLow],
        ),
        boxShadow: selected
            ? [BoxShadow(color: color.withValues(alpha: 0.18), blurRadius: 18, spreadRadius: -2)]
            : null,
      ),
      child: Stack(
        children: [
          body,
          if (brackets && dark)
            Positioned.fill(
              child: IgnorePointer(
                child: CustomPaint(
                  painter: HudCornerBrackets(color: color.withValues(alpha: selected ? 1 : 0.75)),
                ),
              ),
            ),
        ],
      ),
    );

    if (blur) {
      panel = ClipRRect(
        borderRadius: PaiRadii.panel,
        child: BackdropFilter(filter: ImageFilter.blur(sigmaX: 10, sigmaY: 10), child: panel),
      );
    }

    if (onTap != null) {
      panel = Material(
        type: MaterialType.transparency,
        child: InkWell(borderRadius: PaiRadii.panel, onTap: onTap, child: panel),
      );
    }
    return Semantics(container: true, label: semanticLabel, child: panel);
  }
}

extension on HudPanel {
  /// The quiet look: tonal surface, neutral hairline (accent edge when selected), resting shadow, rounded corners.
  Widget _quiet(BuildContext context, PaiDesign design) {
    final color = accent ?? design.accent;
    final radius = design.cardBorderRadius;
    final column = Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (title != null) _QuietTitle(title: title!, icon: leadingIcon, trailing: trailing, color: color),
        Padding(padding: padding, child: child),
      ],
    );
    // The surface is a Material (not a coloured box) so list tiles and ink inside it paint on it; the shadow sits
    // on an uncoloured box around it.
    Widget panel = DecoratedBox(
      decoration: BoxDecoration(
        borderRadius: radius,
        boxShadow: selected
            ? [...design.cardShadow, BoxShadow(color: color.withValues(alpha: 0.12), blurRadius: 16, spreadRadius: -4)]
            : design.cardShadow,
      ),
      child: Material(
        color: design.raised,
        animationDuration: PaiMotion.durationOf(context, PaiMotion.quick),
        shape: RoundedRectangleBorder(
          borderRadius: radius,
          side: BorderSide(color: selected ? color.withValues(alpha: 0.7) : design.hairline),
        ),
        child: column,
      ),
    );
    if (blur) {
      panel = ClipRRect(
        borderRadius: radius,
        child: BackdropFilter(
          filter: ImageFilter.blur(sigmaX: design.glassBlur, sigmaY: design.glassBlur),
          child: panel,
        ),
      );
    }
    if (onTap != null) {
      panel = Material(
        type: MaterialType.transparency,
        child: InkWell(borderRadius: radius, onTap: onTap, child: panel),
      );
    }
    return Semantics(container: true, label: semanticLabel, child: panel);
  }
}

/// Title row of a quiet panel: sentence case, strong text, a small accent icon or dot.
class _QuietTitle extends StatelessWidget {
  const _QuietTitle({required this.title, this.icon, this.trailing, required this.color});
  final String title;
  final IconData? icon;
  final Widget? trailing;
  final Color color;

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    return Padding(
      padding: const EdgeInsets.fromLTRB(PaiSpacing.lg, PaiSpacing.md, PaiSpacing.sm, 0),
      child: ConstrainedBox(
        constraints: const BoxConstraints(minHeight: 32),
        child: Row(
          children: [
            if (icon != null) ...[Icon(icon, size: 18, color: color), const SizedBox(width: PaiSpacing.sm)],
            Expanded(
              child: Text(title, maxLines: 1, overflow: TextOverflow.ellipsis, style: text.titleSmall),
            ),
            ?trailing,
          ],
        ),
      ),
    );
  }
}

class _TitleStrip extends StatelessWidget {
  const _TitleStrip({required this.title, this.icon, this.trailing, required this.color});
  final String title;
  final IconData? icon;
  final Widget? trailing;
  final Color color;

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    return Container(
      padding: const EdgeInsets.fromLTRB(PaiSpacing.lg, PaiSpacing.sm + 2, PaiSpacing.md, PaiSpacing.sm + 2),
      decoration: BoxDecoration(
        border: Border(bottom: BorderSide(color: color.withValues(alpha: 0.22))),
        gradient: LinearGradient(colors: [color.withValues(alpha: 0.10), Colors.transparent]),
      ),
      child: Row(
        children: [
          if (icon != null) ...[
            Icon(icon, size: 16, color: color),
            const SizedBox(width: 8),
          ] else ...[
            Container(
              width: 6,
              height: 6,
              decoration: BoxDecoration(color: color, shape: BoxShape.circle),
            ),
            const SizedBox(width: 8),
          ],
          Expanded(
            child: Text(
              title.toUpperCase(),
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: text.labelMedium?.copyWith(color: color, letterSpacing: 1.8),
            ),
          ),
          ?trailing,
        ],
      ),
    );
  }
}
