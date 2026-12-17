import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../../theme/theme.dart';
import 'pai_glyphs.dart';
import 'pai_icons.dart';
import 'pai_list.dart';

/// The tone of a [PaiNote]: the accent for information, amber for a warning, red for a problem.
enum PaiNoteTone { info, warn, bad }

/// A tinted callout under a form ("After the change ...", "Saving switches server ..."): an icon, an optional bold
/// lead and a muted sentence, on an 11 % tint of the tone with a 28 % border, as on the settings boards.
class PaiNote extends StatelessWidget {
  const PaiNote(
    this.text, {
    super.key,
    this.lead,
    this.tone = PaiNoteTone.info,
    this.action,
    this.glyph,
    this.leadAbove = false,
  });
  final String text;
  final String? lead;
  final PaiNoteTone tone;

  /// Replaces the tone's icon (the approval note uses the shield).
  final PaiGlyph? glyph;

  /// The lead as a heading on its own line beside the icon, the text below it (the editor's approval box).
  final bool leadAbove;

  /// A small button at the right ("Turn on").
  final Widget? action;

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    final color = switch (tone) {
      PaiNoteTone.info => context.design.accentText,
      PaiNoteTone.warn => p.amber,
      PaiNoteTone.bad => p.red,
    };
    final glyph =
        this.glyph ??
        switch (tone) {
          PaiNoteTone.info => PaiGlyphs.info,
          PaiNoteTone.warn => PaiGlyphs.warning,
          PaiNoteTone.bad => PaiGlyphs.error,
        };
    if (leadAbove && lead != null) {
      return Container(
        padding: const EdgeInsets.fromLTRB(14, 12, 14, 12),
        decoration: BoxDecoration(
          color: color.withValues(alpha: .10),
          borderRadius: BorderRadius.circular(12),
          border: Border.all(color: color.withValues(alpha: .28)),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                PaiIcon(glyph, size: 16, color: color),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    lead!,
                    style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w600, color: p.strong),
                  ),
                ),
                if (action != null) ...[const SizedBox(width: 10), action!],
              ],
            ),
            const SizedBox(height: 8),
            Text(text, style: TextStyle(fontSize: 12.5, height: 1.45, color: p.muted)),
          ],
        ),
      );
    }
    return Container(
      padding: const EdgeInsets.fromLTRB(12, 10, 12, 10),
      decoration: BoxDecoration(
        color: color.withValues(alpha: .11),
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: color.withValues(alpha: .28)),
      ),
      child: Row(
        crossAxisAlignment: action == null ? CrossAxisAlignment.start : CrossAxisAlignment.center,
        children: [
          Padding(
            padding: const EdgeInsets.only(top: 1),
            child: PaiIcon(glyph, size: 16, color: color),
          ),
          const SizedBox(width: 10),
          Expanded(
            child: Text.rich(
              TextSpan(
                children: [
                  if (lead != null)
                    TextSpan(
                      text: '$lead ',
                      style: TextStyle(fontWeight: FontWeight.w600, color: p.strong),
                    ),
                  TextSpan(
                    text: text,
                    style: TextStyle(color: p.muted),
                  ),
                ],
              ),
              style: const TextStyle(fontSize: 13, height: 1.45),
            ),
          ),
          if (action != null) ...[const SizedBox(width: 10), action!],
        ],
      ),
    );
  }
}

/// The small grey heading above a grouped card ("Change password", "What PAI may do on it").
class PaiGroupLabel extends StatelessWidget {
  const PaiGroupLabel(this.text, {super.key});
  final String text;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.fromLTRB(4, 0, 4, 6),
    child: Text(
      text,
      style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: context.pai.muted),
    ),
  );
}

/// The muted sentence under a grouped card.
class PaiFootnote extends StatelessWidget {
  const PaiFootnote(this.text, {super.key});
  final String text;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.fromLTRB(4, 6, 4, 0),
    child: Text(text, style: TextStyle(fontSize: 12, height: 1.45, color: context.pai.muted)),
  );
}

/// A boxed text field as on the boards: 28 px in a row (right-aligned, [width] wide) or 34 px on its own line;
/// a red border when [error], the accent when focused. On a phone it grows to 44 px for the finger.
class PaiTextBox extends StatelessWidget {
  const PaiTextBox({
    super.key,
    required this.controller,
    this.hint,
    this.width,
    this.alignRight = false,
    this.obscure = false,
    this.error = false,
    this.large = false,
    this.mono = false,
    this.maxLength,
    this.keyboardType,
    this.onChanged,
    this.onSubmitted,
    this.semanticLabel,
    this.enabled = true,
    this.autofillHints,
    this.bare = false,
    this.autofocus = false,
  });

  final TextEditingController controller;

  /// No box at all: the phone boards' value-at-the-right fields inside a grouped row.
  final bool bare;

  /// Takes the keyboard focus when shown (a dialog's only field).
  final bool autofocus;
  final String? hint;
  final double? width;
  final bool alignRight;
  final bool obscure;
  final bool error;

  /// 34 px high and 14 px text (a field on its own line) instead of 28 px / 13 px (a field in a row).
  final bool large;
  final bool mono;
  final int? maxLength;
  final TextInputType? keyboardType;
  final ValueChanged<String>? onChanged;
  final ValueChanged<String>? onSubmitted;
  final String? semanticLabel;
  final bool enabled;
  final Iterable<String>? autofillHints;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    final size = phone ? 16.0 : (large ? 14.0 : 13.0);
    final radius = large ? 8.0 : 7.0;
    OutlineInputBorder b(Color c, [double w = 1]) => OutlineInputBorder(
      borderRadius: BorderRadius.circular(radius),
      borderSide: BorderSide(color: c, width: w),
    );
    final vertical = phone ? 12.0 : (large ? 9.0 : 6.0);
    final field = TextField(
      controller: controller,
      autofocus: autofocus,
      obscureText: obscure,
      enabled: enabled,
      textAlign: alignRight ? TextAlign.right : TextAlign.left,
      keyboardType: keyboardType,
      autofillHints: autofillHints,
      inputFormatters: [if (maxLength != null) LengthLimitingTextInputFormatter(maxLength)],
      onChanged: onChanged,
      onSubmitted: onSubmitted,
      style: TextStyle(
        fontSize: size,
        color: bare && error ? p.red : p.strong,
        fontFamily: mono ? PaiFonts.mono : null,
      ),
      decoration: InputDecoration(
        isDense: true,
        hintText: hint,
        hintStyle: TextStyle(fontSize: size, color: p.faint),
        filled: !bare,
        fillColor: d.raised,
        contentPadding: bare ? EdgeInsets.zero : EdgeInsets.symmetric(horizontal: large ? 12 : 10, vertical: vertical),
        border: bare ? InputBorder.none : b(error ? p.red : d.hairline),
        enabledBorder: bare ? InputBorder.none : b(error ? p.red : d.hairline),
        disabledBorder: bare ? InputBorder.none : b(d.hairline),
        focusedBorder: bare ? InputBorder.none : b(error ? p.red : d.accent, 1.5),
      ),
    );
    final sized = width == null ? field : SizedBox(width: width, child: field);
    return semanticLabel == null ? sized : Semantics(label: semanticLabel, textField: true, child: sized);
  }
}

/// A row in a grouped card with a title (and a small line under it, red when [subtitleIsError]) at the left and
/// [field] at the right: the settings boards' "Current password ......" rows.
class PaiFieldRow extends StatelessWidget {
  const PaiFieldRow({super.key, required this.title, required this.field, this.subtitle, this.subtitleIsError = false});
  final String title;
  final String? subtitle;
  final bool subtitleIsError;
  final Widget field;

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    final phone = paiIsPhone(context);
    final label = Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      mainAxisSize: MainAxisSize.min,
      children: [
        Text(
          title,
          style: TextStyle(fontSize: phone ? 16 : 13.5, fontWeight: FontWeight.w500, color: p.strong),
        ),
        if (subtitle != null)
          Padding(
            padding: const EdgeInsets.only(top: 1),
            child: Text(
              subtitle!,
              style: TextStyle(fontSize: phone ? 13 : 12, color: subtitleIsError ? p.red : p.muted),
            ),
          ),
      ],
    );
    if (phone) {
      // A phone row: the label at the left, the value filling the rest (the field is bare and right-aligned).
      return ConstrainedBox(
        constraints: const BoxConstraints(minHeight: 48),
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
          child: Row(
            children: [
              label,
              const SizedBox(width: 12),
              Expanded(child: field),
            ],
          ),
        ),
      );
    }
    return ConstrainedBox(
      constraints: const BoxConstraints(minHeight: 44),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
        child: Row(
          children: [
            Expanded(child: label),
            const SizedBox(width: 12),
            field,
          ],
        ),
      ),
    );
  }
}

/// A small form button: [primary] is the accent ("Update password"), otherwise a white one with a hairline
/// ("Cancel", "Test connection"); [danger] gives red text ("Clear index"); [link] is plain accent text.
class PaiFormButton extends StatelessWidget {
  const PaiFormButton(
    this.label, {
    super.key,
    required this.onPressed,
    this.primary = false,
    this.danger = false,
    this.link = false,
    this.expand = false,
    this.busy = false,
  });
  final String label;
  final VoidCallback? onPressed;
  final bool primary;
  final bool danger;
  final bool link;
  final bool expand;
  final bool busy;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    final height = phone ? 44.0 : 30.0;
    final enabled = onPressed != null && !busy;
    final fg = primary ? d.onAccent : (link ? d.accentText : (danger ? p.red : p.strong));
    final r = BorderRadius.circular(phone ? 12 : 8);
    return Semantics(
      button: true,
      enabled: enabled,
      child: Opacity(
        opacity: enabled || busy ? 1 : .45,
        child: Material(
          color: primary ? d.accent : (link ? Colors.transparent : d.raised),
          shape: RoundedRectangleBorder(
            borderRadius: r,
            side: primary || link ? BorderSide.none : BorderSide(color: d.hairlineStrong),
          ),
          child: InkWell(
            onTap: enabled ? onPressed : null,
            borderRadius: r,
            child: Container(
              height: height,
              width: expand ? double.infinity : null,
              padding: EdgeInsets.symmetric(horizontal: link ? 4 : (primary ? 14 : 12)),
              child: Row(
                mainAxisSize: expand ? MainAxisSize.max : MainAxisSize.min,
                mainAxisAlignment: MainAxisAlignment.center,
                children: [
                  if (busy) ...[
                    SizedBox(width: 12, height: 12, child: CircularProgressIndicator(strokeWidth: 1.6, color: fg)),
                    const SizedBox(width: 8),
                  ],
                  Text(
                    label,
                    style: TextStyle(
                      fontSize: phone ? 16 : 13,
                      fontWeight: link ? FontWeight.w500 : FontWeight.w600,
                      color: fg,
                    ),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}
