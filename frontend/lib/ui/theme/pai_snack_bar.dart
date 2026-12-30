import 'dart:math' as math;

import 'package:flutter/material.dart';

/// Keeps every snackbar a compact message in the middle instead of a bar across the whole window: at most [maxWidth]
/// wide, and on a phone at most [maxShare] of the screen. Used as (or inside) `MaterialApp.builder`, so no screen has to
/// size its own.
class PaiSnackBarWidth extends StatelessWidget {
  const PaiSnackBarWidth({super.key, required this.child});

  static const maxWidth = 400.0;
  static const maxShare = 0.85;

  final Widget child;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final width = math.min(
      maxWidth,
      MediaQuery.sizeOf(context).width * maxShare,
    );
    return Theme(
      data: theme.copyWith(
        snackBarTheme: theme.snackBarTheme.copyWith(width: width),
      ),
      child: child,
    );
  }
}
