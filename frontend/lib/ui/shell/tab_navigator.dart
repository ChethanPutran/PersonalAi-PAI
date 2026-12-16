import 'package:flutter/material.dart';

/// One tab's own page stack (the quiet look). A page a tab opens (task details, a request's timeline, saved prompts)
/// is pushed here, so it shows inside the window: the sidebar stays on desktop and the tab bar on phones, as in the
/// reviewed mockups. Dialogs and sheets still go to the app's navigator and cover everything.
///
/// The tab's screen is the stack's first page. Its widget is replaced on every app rebuild, so the first page reads
/// it from a notifier instead of capturing the first instance (which would freeze the screen's inputs).
class PaiTabNavigator extends StatefulWidget {
  const PaiTabNavigator({super.key, required this.child, required this.active});

  /// The tab's screen.
  final Widget child;

  /// Only the visible tab answers the system back gesture; a hidden tab's open pages must not swallow it.
  final bool active;

  @override
  State<PaiTabNavigator> createState() => _PaiTabNavigatorState();
}

class _PaiTabNavigatorState extends State<PaiTabNavigator> {
  final _navigator = GlobalKey<NavigatorState>();
  late final ValueNotifier<Widget> _child = ValueNotifier(widget.child);

  @override
  void didUpdateWidget(PaiTabNavigator old) {
    super.didUpdateWidget(old);
    if (!identical(old.child, widget.child)) _child.value = widget.child;
  }

  @override
  void dispose() {
    _child.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return NavigatorPopHandler(
      enabled: widget.active,
      onPopWithResult: (_) => _navigator.currentState?.maybePop(),
      child: Navigator(
        key: _navigator,
        onGenerateRoute: (settings) => MaterialPageRoute<void>(
          settings: settings,
          builder: (_) => ValueListenableBuilder<Widget>(valueListenable: _child, builder: (_, child, _) => child),
        ),
      ),
    );
  }
}
