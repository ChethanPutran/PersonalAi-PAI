import 'dart:ui' show ImageFilter;

import 'package:flutter/material.dart';

import '../../theme/theme.dart';
import 'pai_icons.dart';
import 'pai_list.dart';

/// The quiet look's dialogs and sheets (design PAI-FE-011, "Flows and dialogs" boards): on a desktop a rounded
/// card over the blurred screen, on a phone a sheet from the bottom with a drag handle. Buttons follow the boards:
/// side by side on the right of a card (Cancel outlined, the action filled), stacked full width on a sheet.
/// The HUD look keeps its own Material dialogs: callers only use these when `!context.design.brackets`.

/// Shows [builder] as a centred card (desktop) or a bottom sheet (phone). [phoneSheet] false keeps the card on a
/// phone too (a short read-only message). [dismissible] false makes the user pick a button.
Future<T?> showPaiDialog<T>(
  BuildContext context, {
  required WidgetBuilder builder,
  bool dismissible = true,
  double maxWidth = 500,
  bool phoneSheet = true,
}) {
  final d = context.design;
  if (paiIsPhone(context) && phoneSheet) {
    return showModalBottomSheet<T>(
      context: context,
      useRootNavigator: true,
      isScrollControlled: true,
      isDismissible: dismissible,
      enableDrag: dismissible,
      showDragHandle: true,
      backgroundColor: d.raised,
      shape: const RoundedRectangleBorder(borderRadius: BorderRadius.vertical(top: Radius.circular(16))),
      builder: (c) => ConstrainedBox(
        constraints: BoxConstraints(maxHeight: MediaQuery.sizeOf(c).height * 0.9),
        child: SafeArea(top: false, child: builder(c)),
      ),
    );
  }
  return showDialog<T>(
    context: context,
    barrierDismissible: dismissible,
    barrierColor: Colors.black.withValues(alpha: 0.32),
    builder: (c) => BackdropFilter(
      filter: ImageFilter.blur(sigmaX: 6, sigmaY: 6),
      child: Dialog(
        backgroundColor: c.design.raised,
        surfaceTintColor: Colors.transparent,
        insetPadding: const EdgeInsets.symmetric(horizontal: 20, vertical: 24),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
        child: ConstrainedBox(
          constraints: BoxConstraints(maxWidth: maxWidth),
          child: builder(c),
        ),
      ),
    ),
  );
}

/// One button of a quiet dialog.
class PaiDialogAction {
  const PaiDialogAction(this.label, this.onPressed, {this.key, this.danger = false, this.autofocus = false});
  final String label;
  final VoidCallback? onPressed;
  final Key? key;

  /// Red: the action deletes, stops or revokes something.
  final bool danger;
  final bool autofocus;
}

/// The padded, scrollable body of a quiet dialog: [children] top to bottom, then the [actions] row (a card) or
/// stack (a sheet). [leading] is an extra quiet action on the left of the row ("Stop it"), last on a sheet.
class PaiDialogBody extends StatelessWidget {
  const PaiDialogBody({
    super.key,
    required this.children,
    this.primary,
    this.secondary,
    this.leading,
    this.sheetLayout,
    this.crossAxisAlignment = CrossAxisAlignment.start,
  });

  final List<Widget> children;
  final PaiDialogAction? primary;
  final PaiDialogAction? secondary;
  final PaiDialogAction? leading;

  /// Stacked full-width buttons; default: on a phone.
  final bool? sheetLayout;
  final CrossAxisAlignment crossAxisAlignment;

  @override
  Widget build(BuildContext context) {
    final sheet = sheetLayout ?? paiIsPhone(context);
    final pad = sheet ? const EdgeInsets.fromLTRB(20, 0, 20, 20) : const EdgeInsets.all(24);
    return SingleChildScrollView(
      padding: pad,
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: crossAxisAlignment,
        children: [
          ...children,
          if (primary != null || secondary != null || leading != null) ...[
            SizedBox(height: sheet ? 20 : 20),
            sheet ? _stack(context) : _row(context),
          ],
        ],
      ),
    );
  }

  Widget _row(BuildContext context) => Row(
    children: [
      if (leading != null) PaiDialogButton(action: leading!, style: PaiDialogButtonStyle.text),
      Expanded(
        child: Wrap(
          alignment: WrapAlignment.end,
          spacing: 10,
          runSpacing: 8,
          children: [
            if (secondary != null) PaiDialogButton(action: secondary!, style: PaiDialogButtonStyle.outlined),
            if (primary != null) PaiDialogButton(action: primary!, style: PaiDialogButtonStyle.filled),
          ],
        ),
      ),
    ],
  );

  Widget _stack(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      if (primary != null) PaiDialogButton(action: primary!, style: PaiDialogButtonStyle.filled, large: true),
      if (secondary != null) ...[
        if (primary != null) const SizedBox(height: 10),
        PaiDialogButton(action: secondary!, style: PaiDialogButtonStyle.grey, large: true),
      ],
      if (leading != null) ...[
        const SizedBox(height: 10),
        PaiDialogButton(action: leading!, style: PaiDialogButtonStyle.text, large: true),
      ],
    ],
  );
}

enum PaiDialogButtonStyle { filled, outlined, grey, text }

/// A dialog button: 34 px with radius 8 on a card, 50 px with radius 12 on a sheet ([large]).
class PaiDialogButton extends StatelessWidget {
  const PaiDialogButton({super.key, required this.action, required this.style, this.large = false});
  final PaiDialogAction action;
  final PaiDialogButtonStyle style;
  final bool large;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final pai = context.pai;
    final enabled = action.onPressed != null;
    final red = d.isDark ? PaiQuiet.danger : const Color(0xFFB91C1C);
    final (bg, fg, border) = switch (style) {
      PaiDialogButtonStyle.filled => (action.danger ? const Color(0xFFB91C1C) : d.accent, Colors.white, null),
      PaiDialogButtonStyle.outlined => (d.raised, action.danger ? red : pai.strong, d.hairlineStrong),
      PaiDialogButtonStyle.grey => (d.field, action.danger ? red : pai.strong, null),
      PaiDialogButtonStyle.text => (Colors.transparent, action.danger ? red : d.accentText, null),
    };
    final r = BorderRadius.circular(large ? 12 : 8);
    return Opacity(
      opacity: enabled ? 1 : 0.45,
      child: Material(
        color: bg,
        shape: RoundedRectangleBorder(
          borderRadius: r,
          side: border == null ? BorderSide.none : BorderSide(color: border),
        ),
        child: InkWell(
          key: action.key,
          autofocus: action.autofocus,
          onTap: action.onPressed,
          borderRadius: r,
          child: Container(
            height: large ? 50 : 34,
            padding: EdgeInsets.symmetric(horizontal: style == PaiDialogButtonStyle.text && !large ? 12 : 16),
            child: Center(
              widthFactor: 1,
              child: Text(
                action.label,
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(fontSize: large ? 16 : 14, fontWeight: FontWeight.w600, color: fg),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// A tinted note inside a dialog: amber for "this is off / not usable", accent for information.
class PaiCallout extends StatelessWidget {
  const PaiCallout({super.key, required this.glyph, required this.child, this.warning = true});
  final PaiGlyph glyph;
  final Widget child;
  final bool warning;

  @override
  Widget build(BuildContext context) {
    final tone = warning ? context.pai.amber : context.design.accentText;
    return Container(
      padding: const EdgeInsets.fromLTRB(12, 11, 12, 11),
      decoration: BoxDecoration(
        color: tone.withValues(alpha: context.design.isDark ? 0.14 : 0.10),
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: tone.withValues(alpha: 0.35)),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Padding(
            padding: const EdgeInsets.only(top: 1),
            child: PaiIcon(glyph, size: 15, color: tone),
          ),
          const SizedBox(width: 10),
          Expanded(
            child: DefaultTextStyle.merge(
              style: TextStyle(fontSize: 13.5, height: 1.45, color: context.pai.strong),
              child: child,
            ),
          ),
        ],
      ),
    );
  }
}

/// The quiet "are you sure?" card (or action sheet on a phone): a small grey [eyebrow] naming where it comes from,
/// the question, what happens, Cancel and the red action. Returns true only on an explicit confirm.
Future<bool> showQuietConfirm(
  BuildContext context, {
  String? eyebrow,
  required String title,
  required String message,
  required String confirmLabel,
  String cancelLabel = 'Cancel',
  bool danger = true,
  Key cancelKey = const Key('destructive-cancel'),
  Key confirmKey = const Key('destructive-confirm'),
  bool autofocusCancel = false,
}) async {
  final ok = await showPaiDialog<bool>(
    context,
    maxWidth: 360,
    builder: (c) {
      final phone = paiIsPhone(c);
      return PaiDialogBody(
        crossAxisAlignment: phone ? CrossAxisAlignment.center : CrossAxisAlignment.start,
        primary: PaiDialogAction(confirmLabel, () => Navigator.pop(c, true), key: confirmKey, danger: danger),
        secondary: PaiDialogAction(
          cancelLabel,
          () => Navigator.pop(c, false),
          key: cancelKey,
          autofocus: autofocusCancel,
        ),
        children: [
          if (eyebrow != null) ...[
            Text(
              eyebrow,
              style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600, color: c.pai.muted),
            ),
            const SizedBox(height: 8),
          ],
          Text(
            title,
            textAlign: phone ? TextAlign.center : TextAlign.start,
            style: TextStyle(fontSize: phone ? 20 : 19, fontWeight: FontWeight.w700, color: c.pai.strong),
          ),
          const SizedBox(height: 10),
          Text(
            message,
            textAlign: phone ? TextAlign.center : TextAlign.start,
            style: TextStyle(fontSize: 14, height: 1.5, color: c.pai.muted),
          ),
        ],
      );
    },
  );
  return ok == true;
}
