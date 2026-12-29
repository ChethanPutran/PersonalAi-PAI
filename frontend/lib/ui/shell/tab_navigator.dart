import 'package:flutter/material.dart';

/// The page stack of the tab on screen, as the shell around it sees it: the shell takes the tab back to its own screen
/// when its entry is tapped again, and leaves the system back button to the tab while it has pages open.
class PaiTabStack {
  GlobalKey<NavigatorState>? _active;

  /// Whether the visible tab shows a page on top of its own screen.
  bool get hasOpenPages => _active?.currentState?.canPop() ?? false;

  /// Closes the visible tab's open pages, back to its own screen.
  void showRoot() => _closePages(_active?.currentState);
}

/// Hands the shell's [PaiTabStack] to the tabs below it.
class PaiTabStackScope extends InheritedWidget {
  const PaiTabStackScope({super.key, required this.stack, required super.child});

  final PaiTabStack stack;

  static PaiTabStack? maybeOf(BuildContext context) =>
      context.dependOnInheritedWidgetOfExactType<PaiTabStackScope>()?.stack;

  @override
  bool updateShouldNotify(PaiTabStackScope old) => old.stack != stack;
}

/// A page that stays open when its tab is left, because closing it would end something the user is running (a terminal).
class PaiKeptPageRoute<T> extends MaterialPageRoute<T> {
  PaiKeptPageRoute({required super.builder});
}

/// Removes the pages above the tab's own screen, without an animation: a hidden tab's animations are paused, so an
/// animated pop would only finish (visibly) the next time the tab is opened. Stops at a page that must not be closed
/// for the user: one that refuses to pop (unsaved changes, a voice call) or a [PaiKeptPageRoute].
void _closePages(NavigatorState? navigator) {
  if (navigator == null) return;
  while (true) {
    Route<void>? top;
    navigator.popUntil((route) {
      top = route;
      return true; // only looks at the top page
    });
    final route = top;
    if (route == null || route.isFirst || route is PaiKeptPageRoute) return;
    if (route.popDisposition == RoutePopDisposition.doNotPop) return;
    navigator.removeRoute(route);
  }
}

/// One tab's own page stack (the quiet look). A page a tab opens (task details, a request's timeline, saved prompts)
/// is pushed here, so it shows inside the window: the sidebar stays on desktop and the tab bar on phones, as in the
/// reviewed mockups. Dialogs and sheets still go to the app's navigator and cover everything.
///
/// Leaving the tab closes its open pages, so choosing it again always shows its own screen and never the page that
/// happened to be open last time.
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

  PaiTabStack? _stack;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    _stack = PaiTabStackScope.maybeOf(context);
    if (widget.active) _stack?._active = _navigator;
  }

  @override
  void didUpdateWidget(PaiTabNavigator old) {
    super.didUpdateWidget(old);
    if (widget.active) _stack?._active = _navigator;
    if (old.active && !widget.active) {
      // After this frame: the navigator cannot change while the tree is being built.
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted && !widget.active) _closePages(_navigator.currentState);
      });
    }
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
