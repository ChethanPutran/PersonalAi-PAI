import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';

/// The pieces of look and feel that Flutter normally changes per platform, pinned to ONE behaviour so PAI feels the
/// same on Android, iOS, the web, Linux, macOS and Windows. (Colours, type, shapes and density are already one
/// [ThemeData] everywhere; fonts are bundled, not the system's.)
abstract final class PaiPlatform {
  /// The same page transition everywhere (Flutter's default is a different one on Android and iOS).
  static const PageTransitionsTheme pageTransitions = PageTransitionsTheme(builders: {
    TargetPlatform.android: ZoomPageTransitionsBuilder(),
    TargetPlatform.iOS: ZoomPageTransitionsBuilder(),
    TargetPlatform.macOS: ZoomPageTransitionsBuilder(),
    TargetPlatform.linux: ZoomPageTransitionsBuilder(),
    TargetPlatform.windows: ZoomPageTransitionsBuilder(),
    TargetPlatform.fuchsia: ZoomPageTransitionsBuilder(),
  });
}

/// One scroll feel on every platform: no iOS rubber-band bounce, and every pointer can drag a list (the mouse and
/// trackpad on desktop and web, a finger or stylus on touch screens).
class PaiScrollBehavior extends MaterialScrollBehavior {
  const PaiScrollBehavior();

  @override
  Set<PointerDeviceKind> get dragDevices => {
        PointerDeviceKind.touch,
        PointerDeviceKind.mouse,
        PointerDeviceKind.trackpad,
        PointerDeviceKind.stylus,
        PointerDeviceKind.invertedStylus,
      };

  @override
  ScrollPhysics getScrollPhysics(BuildContext context) => const ClampingScrollPhysics();
}
