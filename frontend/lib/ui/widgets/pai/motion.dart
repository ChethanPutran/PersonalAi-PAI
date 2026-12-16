import 'package:flutter/material.dart';

import '../../theme/theme.dart';

/// Fades and slides its child in once, when it first appears (design PAI-FE-011, `PaiMotion`). [index] staggers
/// siblings: item `i` waits `i x PaiMotion.stagger`, capped at [PaiMotion.staggerMax] items so long lists never make
/// the user wait. Nothing moves when the platform asks for reduced motion; the child is then shown at once.
class FadeSlideIn extends StatefulWidget {
  /// Creates an entrance animation for [child].
  const FadeSlideIn({super.key, required this.child, this.index = 0, this.offset = PaiMotion.enterOffset});

  final Widget child;

  /// Position among siblings that enter together.
  final int index;

  /// Distance travelled upwards while entering.
  final double offset;

  @override
  State<FadeSlideIn> createState() => _FadeSlideInState();
}

class _FadeSlideInState extends State<FadeSlideIn> with SingleTickerProviderStateMixin {
  late final AnimationController _c = AnimationController(vsync: this, duration: PaiMotion.entrance);
  late final Animation<double> _t = CurvedAnimation(parent: _c, curve: PaiMotion.emphasized);
  bool _started = false;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_started) return;
    _started = true;
    if (!PaiMotion.of(context)) {
      _c.value = 1;
      return;
    }
    final wait = PaiMotion.stagger * widget.index.clamp(0, PaiMotion.staggerMax);
    if (wait == Duration.zero) {
      _c.forward();
    } else {
      Future<void>.delayed(wait, () {
        if (mounted) _c.forward();
      });
    }
  }

  @override
  void dispose() {
    _c.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return AnimatedBuilder(
      animation: _t,
      child: widget.child,
      builder: (context, child) {
        final v = _t.value;
        if (v >= 1) return child!;
        return Opacity(
          opacity: v,
          child: Transform.translate(offset: Offset(0, (1 - v) * widget.offset), child: child),
        );
      },
    );
  }
}

/// Scales its child down slightly while it is pressed, and lifts it on hover (mouse). Wrap tappable cards with it;
/// it does not handle the tap itself, so the child keeps its own `InkWell` and semantics.
class PressScale extends StatefulWidget {
  /// Creates press/hover feedback around [child]. [enabled] false makes it inert.
  const PressScale({super.key, required this.child, this.enabled = true});

  final Widget child;
  final bool enabled;

  @override
  State<PressScale> createState() => _PressScaleState();
}

class _PressScaleState extends State<PressScale> {
  bool _down = false;
  bool _hover = false;

  void _set({bool? down, bool? hover}) {
    if (!widget.enabled) return;
    setState(() {
      _down = down ?? _down;
      _hover = hover ?? _hover;
    });
  }

  @override
  Widget build(BuildContext context) {
    if (!widget.enabled || !PaiMotion.of(context)) return widget.child;
    final scale = _down ? PaiMotion.pressScale : 1.0;
    return MouseRegion(
      onEnter: (_) => _set(hover: true),
      onExit: (_) => _set(hover: false, down: false),
      child: Listener(
        onPointerDown: (_) => _set(down: true),
        onPointerUp: (_) => _set(down: false),
        onPointerCancel: (_) => _set(down: false),
        child: AnimatedSlide(
          offset: Offset(0, _hover && !_down ? -0.01 : 0),
          duration: PaiMotion.quick,
          curve: PaiMotion.standard,
          child: AnimatedScale(
            scale: scale,
            duration: _down ? PaiMotion.instant : PaiMotion.quick,
            curve: PaiMotion.standard,
            child: widget.child,
          ),
        ),
      ),
    );
  }
}
