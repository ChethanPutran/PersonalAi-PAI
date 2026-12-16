import 'package:flutter/material.dart';

import '../theme/theme.dart';
import 'tab_navigator.dart';

/// Keeps every tab alive (state survives, like IndexedStack) but cross-fades between them and
/// pauses the tickers/animations of hidden tabs, so only the visible screen does work. In the quiet look each tab
/// has its own page stack ([PaiTabNavigator]), so a page a tab opens keeps the sidebar or tab bar around it.
class PaiTabSwitcher extends StatefulWidget {
  const PaiTabSwitcher({
    super.key,
    required this.index,
    required this.children,
    this.duration = const Duration(milliseconds: 180),
  });

  final int index;
  final List<Widget> children;
  final Duration duration;

  @override
  State<PaiTabSwitcher> createState() => _PaiTabSwitcherState();
}

class _PaiTabSwitcherState extends State<PaiTabSwitcher> with SingleTickerProviderStateMixin {
  late final AnimationController _fade = AnimationController(vsync: this, duration: widget.duration, value: 1);
  late final Animation<double> _curve = CurvedAnimation(parent: _fade, curve: Curves.easeOut);
  int? _previous;

  @override
  void didUpdateWidget(PaiTabSwitcher old) {
    super.didUpdateWidget(old);
    if (old.index != widget.index) {
      _previous = old.index;
      _fade.forward(from: 0).whenComplete(() {
        if (mounted) setState(() => _previous = null);
      });
    }
  }

  @override
  void dispose() {
    _fade.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return AnimatedBuilder(
      animation: _curve,
      builder: (context, _) {
        return Stack(
          fit: StackFit.expand,
          children: [
            // Keyed so reordering (active painted last, on top) never rebuilds a tab's state.
            for (final i in [
              for (var i = 0; i < widget.children.length; i++)
                if (i != widget.index) i,
              widget.index,
            ])
              KeyedSubtree(
                key: ValueKey('tab-$i'),
                child: _slot(i, active: i == widget.index, leaving: i == _previous),
              ),
          ],
        );
      },
    );
  }

  Widget _slot(int i, {required bool active, required bool leaving}) {
    final visible = active || leaving;
    // The incoming tab fades in over the outgoing one (which stays opaque underneath).
    final opacity = active ? _curve.value : 1.0;
    return Offstage(
      offstage: !visible,
      child: TickerMode(
        enabled: active,
        child: IgnorePointer(
          ignoring: !active,
          child: ExcludeFocus(
            excluding: !active,
            child: Opacity(
              opacity: opacity.clamp(0.0, 1.0),
              child: context.design.brackets
                  ? widget.children[i]
                  : PaiTabNavigator(active: active, child: widget.children[i]),
            ),
          ),
        ),
      ),
    );
  }
}
