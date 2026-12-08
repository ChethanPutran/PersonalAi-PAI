import 'package:flutter/material.dart';

/// Shows a "back to top" button over a long scrollable once the user has scrolled down.
/// Wrap the scrollable; it listens to the scroll notifications of its own child, so no
/// controller has to be shared. Nested/horizontal scrollables are ignored.
class BackToTop extends StatefulWidget {
  const BackToTop({super.key, required this.child, this.threshold = 600});
  final Widget child;
  final double threshold;

  @override
  State<BackToTop> createState() => _BackToTopState();
}

class _BackToTopState extends State<BackToTop> {
  bool _show = false;
  ScrollPosition? _position;

  bool _onScroll(ScrollNotification n) {
    if (n.depth != 0 || n.metrics.axis != Axis.vertical) return false;
    final show = n.metrics.pixels > widget.threshold;
    if (show != _show) setState(() => _show = show);
    return false;
  }

  bool _capture(ScrollNotification n) {
    if (n.depth == 0 && n.metrics.axis == Axis.vertical) {
      _position = Scrollable.maybeOf(n.context!)?.position;
    }
    return false;
  }

  @override
  Widget build(BuildContext context) {
    return Stack(
      children: [
        NotificationListener<ScrollNotification>(
          onNotification: (n) => _capture(n) | _onScroll(n),
          child: widget.child,
        ),
        Positioned(
          right: 16,
          bottom: 16,
          child: IgnorePointer(
            ignoring: !_show,
            child: AnimatedOpacity(
              opacity: _show ? 1 : 0,
              duration: const Duration(milliseconds: 150),
              child: FloatingActionButton.small(
                key: const Key('back-to-top'),
                tooltip: 'Back to top',
                onPressed: () => _position?.animateTo(
                  0,
                  duration: const Duration(milliseconds: 300),
                  curve: Curves.easeOut,
                ),
                child: const Icon(Icons.keyboard_arrow_up),
              ),
            ),
          ),
        ),
      ],
    );
  }
}
