import 'package:flutter/material.dart';

import '../../theme/theme.dart';
import '../pai/pai_glyphs.dart';
import '../pai/pai_list.dart';
import 'glow_button.dart';
import 'hud_panel.dart';

// The quiet look's states (boards StatesEmpty / StatesError / StatesLoading, PAI-FE-011): a soft tile with a line
// icon, a short sentence-case title, what it means and one action; errors say what happened and what to do next,
// with the technical reason folded away; loading keeps the layout still with rows shaped like the real ones.

/// Empty list / nothing-here state.
class HudEmptyState extends StatelessWidget {
  const HudEmptyState({super.key, required this.icon, required this.title, this.message, this.action});
  final IconData icon;
  final String title;
  final String? message;
  final Widget? action;

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _quietEmpty(context);
    final scheme = Theme.of(context).colorScheme;
    final text = Theme.of(context).textTheme;
    return Center(
      child: Padding(
        padding: const EdgeInsets.all(PaiSpacing.xl),
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 380),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Container(
                width: 72,
                height: 72,
                decoration: BoxDecoration(
                  shape: BoxShape.circle,
                  border: Border.all(color: scheme.primary.withValues(alpha: 0.4)),
                  boxShadow: [
                    BoxShadow(color: scheme.primary.withValues(alpha: 0.18), blurRadius: 24, spreadRadius: -4),
                  ],
                ),
                child: Icon(icon, size: 30, color: scheme.primary),
              ),
              const SizedBox(height: PaiSpacing.lg),
              Text(
                title.toUpperCase(),
                textAlign: TextAlign.center,
                style: text.titleMedium?.copyWith(letterSpacing: 2),
              ),
              if (message != null) ...[
                const SizedBox(height: PaiSpacing.sm),
                Text(
                  message!,
                  textAlign: TextAlign.center,
                  style: text.bodyMedium?.copyWith(color: scheme.onSurfaceVariant),
                ),
              ],
              if (action != null) ...[const SizedBox(height: PaiSpacing.lg), action!],
            ],
          ),
        ),
      ),
    );
  }
}

extension on HudEmptyState {
  Widget _quietEmpty(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return Center(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(28),
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 360),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Container(
                key: const Key('empty-tile'),
                width: 52,
                height: 52,
                decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(12)),
                child: Icon(icon, size: 24, color: p.muted),
              ),
              const SizedBox(height: 16),
              Text(
                title,
                textAlign: TextAlign.center,
                style: TextStyle(fontSize: 17, fontWeight: FontWeight.w700, color: p.strong),
              ),
              if (message != null) ...[
                const SizedBox(height: 8),
                Text(
                  message!,
                  textAlign: TextAlign.center,
                  style: TextStyle(fontSize: 14, height: 1.5, color: p.muted),
                ),
              ],
              if (action != null) ...[const SizedBox(height: 18), action!],
            ],
          ),
        ),
      ),
    );
  }
}

/// Failure state with a Retry action and the technical reason (selectable) underneath.
class HudErrorState extends StatelessWidget {
  const HudErrorState({
    super.key,
    required this.title,
    this.message,
    this.details,
    this.onRetry,
    this.retryLabel = 'Retry',
  });
  final String title;
  final String? message;
  final String? details;
  final VoidCallback? onRetry;
  final String retryLabel;

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _QuietError(this);
    final scheme = Theme.of(context).colorScheme;
    final text = Theme.of(context).textTheme;
    return Center(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(PaiSpacing.xl),
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 460),
          child: HudPanel(
            accent: scheme.error,
            padding: const EdgeInsets.all(PaiSpacing.xl),
            semanticLabel: 'Error: $title',
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Icon(Icons.warning_amber_rounded, color: scheme.error, size: 26),
                    const SizedBox(width: 10),
                    Expanded(
                      child: Text(
                        title.toUpperCase(),
                        style: text.titleMedium?.copyWith(color: scheme.error, letterSpacing: 1.6),
                      ),
                    ),
                  ],
                ),
                if (message != null) ...[const SizedBox(height: PaiSpacing.md), Text(message!, style: text.bodyMedium)],
                if (details != null) ...[
                  const SizedBox(height: PaiSpacing.md),
                  Container(
                    width: double.infinity,
                    padding: const EdgeInsets.all(PaiSpacing.md),
                    decoration: BoxDecoration(
                      color: Colors.black.withValues(alpha: 0.25),
                      borderRadius: BorderRadius.circular(PaiRadii.sm),
                      border: Border.all(color: scheme.error.withValues(alpha: 0.25)),
                    ),
                    child: ConstrainedBox(
                      constraints: const BoxConstraints(maxHeight: 132),
                      child: SingleChildScrollView(
                        child: SelectableText(details!, style: PaiText.mono(size: 12, color: scheme.onSurfaceVariant)),
                      ),
                    ),
                  ),
                ],
                if (onRetry != null) ...[
                  const SizedBox(height: PaiSpacing.lg),
                  Align(
                    alignment: Alignment.centerRight,
                    child: GlowButton(
                      label: retryLabel,
                      icon: Icons.refresh,
                      onPressed: onRetry,
                      variant: GlowVariant.outline,
                    ),
                  ),
                ],
              ],
            ),
          ),
        ),
      ),
    );
  }
}

/// The quiet error card: a red tile, what happened, what to do, the technical reason behind "Details", Try again.
class _QuietError extends StatefulWidget {
  const _QuietError(this.state);
  final HudErrorState state;

  @override
  State<_QuietError> createState() => _QuietErrorState();
}

class _QuietErrorState extends State<_QuietError> {
  bool _details = false;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final s = widget.state;
    final retryLabel = s.retryLabel == 'Retry' ? 'Try again' : s.retryLabel;
    return Center(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(24),
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 460),
          child: Semantics(
            container: true,
            label: 'Error: ${s.title}',
            child: Container(
              padding: const EdgeInsets.all(18),
              decoration: BoxDecoration(
                color: d.raised,
                borderRadius: BorderRadius.circular(12),
                border: Border.all(color: d.hairline),
              ),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      PaiTile(PaiGlyphs.error, color: p.red, size: 28),
                      const SizedBox(width: 12),
                      Expanded(
                        child: Text(
                          s.title,
                          style: TextStyle(fontSize: 15.5, fontWeight: FontWeight.w700, color: p.strong),
                        ),
                      ),
                    ],
                  ),
                  if (s.message != null) ...[
                    const SizedBox(height: 10),
                    Text(s.message!, style: TextStyle(fontSize: 14, height: 1.45, color: p.muted)),
                  ],
                  if (_details && s.details != null) ...[
                    const SizedBox(height: 12),
                    Container(
                      key: const Key('error-details'),
                      width: double.infinity,
                      padding: const EdgeInsets.all(12),
                      decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(8)),
                      child: ConstrainedBox(
                        constraints: const BoxConstraints(maxHeight: 132),
                        child: SingleChildScrollView(
                          child: SelectableText(s.details!, style: PaiText.mono(size: 12, color: p.muted)),
                        ),
                      ),
                    ),
                  ],
                  if (s.onRetry != null || s.details != null) ...[
                    const SizedBox(height: 16),
                    Wrap(
                      spacing: 8,
                      runSpacing: 8,
                      children: [
                        if (s.onRetry != null)
                          PaiPillButton(
                            key: const Key('error-retry'),
                            label: retryLabel,
                            radius: 8,
                            height: 32,
                            onPressed: s.onRetry,
                          ),
                        if (s.details != null)
                          PaiPillButton(
                            key: const Key('error-show-details'),
                            label: _details ? 'Hide details' : 'Details',
                            filled: false,
                            outlined: true,
                            radius: 8,
                            height: 32,
                            onPressed: () => setState(() => _details = !_details),
                          ),
                      ],
                    ),
                  ],
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// Shimmering placeholder block.
class HudSkeleton extends StatefulWidget {
  const HudSkeleton({super.key, this.height = 16, this.width, this.radius = PaiRadii.sm});
  final double height;
  final double? width;
  final double radius;

  @override
  State<HudSkeleton> createState() => _HudSkeletonState();
}

class _HudSkeletonState extends State<HudSkeleton> with SingleTickerProviderStateMixin {
  late final AnimationController _c = AnimationController(vsync: this, duration: const Duration(milliseconds: 1500));

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (MediaQuery.disableAnimationsOf(context)) {
      _c.stop();
    } else if (!_c.isAnimating) {
      _c.repeat();
    }
  }

  @override
  void dispose() {
    _c.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final quiet = !context.design.brackets;
    final base = quiet ? context.design.field : Theme.of(context).colorScheme.surfaceContainerHigh;
    final hi = quiet
        ? Color.alphaBlend(context.pai.strong.withValues(alpha: 0.05), context.design.field)
        : Theme.of(context).colorScheme.primary.withValues(alpha: 0.18);
    return AnimatedBuilder(
      animation: _c,
      builder: (_, _) => Container(
        width: widget.width,
        height: widget.height,
        decoration: BoxDecoration(
          borderRadius: BorderRadius.circular(widget.radius),
          gradient: LinearGradient(
            begin: Alignment(-1 + 3 * _c.value - 1, 0),
            end: Alignment(1 + 3 * _c.value - 1, 0),
            colors: [base, hi, base],
            stops: const [0.3, 0.5, 0.7],
          ),
        ),
      ),
    );
  }
}

/// A few panel-shaped skeleton rows, used while a list loads.
class HudSkeletonList extends StatelessWidget {
  const HudSkeletonList({super.key, this.count = 4});
  final int count;

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) {
      // Rows shaped like the quiet lists: a tile, a title and a subtitle line, a pill at the right.
      const widths = [(0.62, 0.34), (0.8, 0.3), (0.52, 0.4), (0.68, 0.25)];
      return ListView.builder(
        key: const Key('skeleton-list'),
        physics: const NeverScrollableScrollPhysics(),
        padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 16),
        itemCount: count,
        itemBuilder: (_, i) {
          final (a, b) = widths[i % widths.length];
          return Padding(
            padding: const EdgeInsets.symmetric(vertical: 11),
            child: Row(
              children: [
                const HudSkeleton(width: 28, height: 28, radius: 7),
                const SizedBox(width: 12),
                Expanded(
                  child: LayoutBuilder(
                    builder: (_, c) => Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        HudSkeleton(width: c.maxWidth * a, height: 11, radius: 6),
                        const SizedBox(height: 7),
                        HudSkeleton(width: c.maxWidth * b, height: 9, radius: 5),
                      ],
                    ),
                  ),
                ),
                const SizedBox(width: 16),
                const HudSkeleton(width: 56, height: 18, radius: 9),
              ],
            ),
          );
        },
      );
    }
    return ListView.separated(
      physics: const NeverScrollableScrollPhysics(),
      padding: const EdgeInsets.all(PaiSpacing.lg),
      itemCount: count,
      separatorBuilder: (_, _) => const SizedBox(height: PaiSpacing.md),
      itemBuilder: (_, _) => const HudPanel(
        brackets: false,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            HudSkeleton(height: 16, width: 180),
            SizedBox(height: 10),
            HudSkeleton(height: 12),
            SizedBox(height: 6),
            HudSkeleton(height: 12, width: 120),
          ],
        ),
      ),
    );
  }
}
