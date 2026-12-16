import 'package:flutter/widgets.dart';

/// Motion tokens (design PAI-FE-011): every duration and curve the UI animates with. One place, so motion feels
/// the same everywhere and can be tuned (or switched off) in one go.
///
/// Rules: motion explains a change (something appeared, moved, finished); it never delays an action. Entrances use
/// [emphasized], state changes [standard], exits [exit] and are shorter. Everything collapses to no motion when the
/// system asks for reduced motion ([PaiMotion.of]).
abstract final class PaiMotion {
  /// Press feedback, hover tint, checkbox ticks.
  static const Duration instant = Duration(milliseconds: 90);

  /// Small state changes: colour, opacity, an icon swap.
  static const Duration quick = Duration(milliseconds: 160);

  /// Size changes, expanding sections, a card lifting.
  static const Duration standardDuration = Duration(milliseconds: 240);

  /// Entrances of screens, sheets and list items.
  static const Duration entrance = Duration(milliseconds: 360);

  /// Large, rare transitions (the Home hero).
  static const Duration slow = Duration(milliseconds: 520);

  /// Gap between the entrances of consecutive list items; only the first [staggerMax] items wait.
  static const Duration stagger = Duration(milliseconds: 40);
  static const int staggerMax = 8;

  /// State changes.
  static const Curve standard = Curves.easeOutCubic;

  /// Entrances: fast start, long soft landing.
  static const Curve emphasized = Curves.easeOutQuint;

  /// Exits: leave quickly.
  static const Curve exit = Curves.easeInCubic;

  /// Scale of a pressed card or button.
  static const double pressScale = 0.97;

  /// Distance (logical pixels) an entering item travels.
  static const double enterOffset = 12;

  /// Whether motion is wanted here (false when the platform asks for reduced motion, and in golden tests).
  static bool of(BuildContext context) => !(MediaQuery.maybeDisableAnimationsOf(context) ?? false);

  /// [duration], or zero when motion is off at [context].
  static Duration durationOf(BuildContext context, Duration duration) => of(context) ? duration : Duration.zero;
}
