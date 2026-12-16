import 'package:flutter/material.dart';

import '../../theme/theme.dart';

enum GlowVariant { primary, outline, danger, ghost }

/// Primary action button with a soft cyan glow. ≥ 48dp tall, text-scale safe.
class GlowButton extends StatelessWidget {
  const GlowButton({
    super.key,
    required this.label,
    required this.onPressed,
    this.icon,
    this.variant = GlowVariant.primary,
    this.expanded = false,
    this.loading = false,
    this.dense = false,
  });

  final String label;
  final VoidCallback? onPressed;
  final IconData? icon;
  final GlowVariant variant;
  final bool expanded;
  final bool loading;
  final bool dense;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final design = context.design;
    final hud = design.uppercaseLabels;
    final radius = BorderRadius.circular(design.controlRadius);
    final enabled = onPressed != null && !loading;
    final base = variant == GlowVariant.danger ? scheme.error : scheme.primary;
    final filled = variant == GlowVariant.primary;
    final fg = !enabled
        ? scheme.onSurfaceVariant.withValues(alpha: 0.6)
        : filled
        ? scheme.onPrimary
        : base;
    final bg = !enabled
        ? scheme.surfaceContainerHighest
        : filled
        ? base
        : (variant == GlowVariant.danger ? base.withValues(alpha: 0.08) : Colors.transparent);
    // Quiet: an outline button is neutral (text colour, hairline border); the accent is kept for the primary one.
    final quietOutline = !hud && variant == GlowVariant.outline;
    final shownFg = quietOutline && enabled ? scheme.onSurface : fg;

    final content = Row(
      mainAxisSize: expanded ? MainAxisSize.max : MainAxisSize.min,
      mainAxisAlignment: MainAxisAlignment.center,
      children: [
        if (loading)
          SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2, color: shownFg))
        else if (icon != null)
          Icon(icon, size: 20, color: shownFg),
        if (loading || icon != null) const SizedBox(width: 8),
        Flexible(
          child: Text(
            hud ? label.toUpperCase() : label,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: Theme.of(context).textTheme.labelLarge?.copyWith(color: shownFg, letterSpacing: hud ? 1.4 : null),
          ),
        ),
      ],
    );

    return Semantics(
      button: true,
      enabled: enabled,
      label: label,
      excludeSemantics: true,
      child: DecoratedBox(
        decoration: BoxDecoration(
          borderRadius: radius,
          // Only the primary action glows (HUD) or casts a soft accent shadow (quiet); others keep a clean border.
          boxShadow: enabled && filled
              ? (hud
                    ? [BoxShadow(color: base.withValues(alpha: 0.35), blurRadius: 18, spreadRadius: -4)]
                    : [
                        BoxShadow(
                          color: base.withValues(alpha: 0.22),
                          blurRadius: 12,
                          offset: const Offset(0, 4),
                          spreadRadius: -4,
                        ),
                      ])
              : null,
        ),
        child: Material(
          color: bg,
          shape: RoundedRectangleBorder(
            borderRadius: radius,
            side: variant == GlowVariant.primary || variant == GlowVariant.ghost
                ? BorderSide.none
                : BorderSide(
                    color: !enabled
                        ? scheme.outlineVariant
                        : quietOutline
                        ? scheme.outline
                        : base.withValues(alpha: 0.7),
                  ),
          ),
          child: InkWell(
            borderRadius: radius,
            onTap: enabled ? onPressed : null,
            child: ConstrainedBox(
              constraints: BoxConstraints(minHeight: dense ? 40 : kMinTouch, minWidth: kMinTouch),
              child: Padding(
                padding: EdgeInsets.symmetric(horizontal: dense ? 14 : 20, vertical: 10),
                child: content,
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// Round icon button with a hairline ring. [tooltip] is mandatory: it is the screen-reader label.
class HudIconButton extends StatelessWidget {
  const HudIconButton({
    super.key,
    required this.icon,
    required this.tooltip,
    required this.onPressed,
    this.active = false,
    this.color,
    this.size = kMinTouch,
    this.filled = false,
  });

  final IconData icon;
  final String tooltip;
  final VoidCallback? onPressed;
  final bool active;
  final Color? color;
  final double size;
  final bool filled;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final c = color ?? (active ? scheme.primary : scheme.onSurfaceVariant);
    final enabled = onPressed != null;
    // Quiet: a filled icon button is a solid accent disc (the one prominent action, e.g. send).
    final solid = filled && !context.design.brackets;
    return Tooltip(
      message: tooltip,
      child: Semantics(
        button: true,
        enabled: enabled,
        label: tooltip,
        excludeSemantics: true,
        child: SizedBox(
          width: size < kMinTouch ? kMinTouch : size,
          height: size < kMinTouch ? kMinTouch : size,
          child: Center(
            child: Material(
              color: solid
                  ? (enabled ? c : scheme.surfaceContainerHighest)
                  : filled
                  ? c.withValues(alpha: 0.16)
                  : (active ? c.withValues(alpha: 0.10) : Colors.transparent),
              // Quiet: no ring around a plain icon button (a ring on every icon is noise); active/filled keep one.
              shape: CircleBorder(
                side: !context.design.brackets && (solid || (!active && !filled))
                    ? BorderSide.none
                    : BorderSide(color: c.withValues(alpha: enabled ? (active || filled ? 0.8 : 0.35) : 0.15)),
              ),
              child: InkWell(
                customBorder: const CircleBorder(),
                onTap: onPressed,
                child: SizedBox(
                  width: size,
                  height: size,
                  child: Icon(
                    icon,
                    size: size * 0.46,
                    color: solid
                        ? (enabled ? context.design.onAccent : context.pai.faint)
                        : (enabled ? c : c.withValues(alpha: 0.4)),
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
