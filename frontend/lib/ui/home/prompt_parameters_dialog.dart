import 'package:flutter/material.dart';

import '../../home/prompt_template.dart';
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';

/// Asks for the blanks of [template] and returns the finished request, or null when the user cancels.
///
/// The quiet look follows the SavedPrompts boards: a 460 px dialog on wider screens (one field per blank with its
/// "n / 500" counter, a "Your request" preview, Cancel / Use and a note that nothing runs yet) and a bottom sheet on
/// phones. The HUD look keeps its plain dialog.
Future<String?> showPromptParametersDialog(BuildContext context, PromptTemplate template) {
  if (!context.design.brackets && paiIsPhone(context)) {
    return showModalBottomSheet<String>(
      useRootNavigator: true,
      context: context,
      isScrollControlled: true,
      useSafeArea: true,
      showDragHandle: false, // the sheet draws the board's own handle
      backgroundColor: context.design.base,
      barrierColor: Colors.black.withValues(alpha: 0.38),
      shape: const RoundedRectangleBorder(borderRadius: BorderRadius.vertical(top: Radius.circular(14))),
      builder: (_) => _PromptParametersDialog(template: template, sheet: true),
    );
  }
  return showDialog<String>(
    context: context,
    barrierColor: context.design.brackets ? null : Colors.black.withValues(alpha: 0.32),
    builder: (_) => _PromptParametersDialog(template: template),
  );
}

/// [template] with its blanks drawn as chips: `{name}` on wide screens, `[name]` in bold accent on phones (the
/// boards' two spellings).
class PromptTemplateText extends StatelessWidget {
  /// Creates the text.
  const PromptTemplateText(this.template, {super.key, this.size = 14, this.color, this.chips = true});

  /// The prompt.
  final PromptTemplate template;

  /// Font size.
  final double size;

  /// Colour of the plain text; default the strong text colour.
  final Color? color;

  /// Blanks as `{name}` chips on the field colour; false = `[name]` in bold accent.
  final bool chips;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final style = TextStyle(fontSize: size, height: 1.5, color: color ?? context.pai.strong);
    return Text.rich(
      TextSpan(
        style: style,
        children: [
          for (final part in template.segments)
            if (!part.blank)
              TextSpan(text: part.text)
            else if (chips)
              WidgetSpan(
                alignment: PlaceholderAlignment.middle,
                child: Container(
                  margin: const EdgeInsets.symmetric(horizontal: 1),
                  padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 1),
                  decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(5)),
                  child: Text(
                    '{${part.text}}',
                    style: style.copyWith(color: d.accentText, fontWeight: FontWeight.w600, height: 1.3),
                  ),
                ),
              )
            else
              TextSpan(
                text: '[${part.text}]',
                style: TextStyle(color: d.accentText, fontWeight: FontWeight.w700),
              ),
        ],
      ),
    );
  }
}

class _PromptParametersDialog extends StatefulWidget {
  const _PromptParametersDialog({required this.template, this.sheet = false});

  final PromptTemplate template;

  /// Drawn as the phone's bottom sheet (quiet look).
  final bool sheet;

  @override
  State<_PromptParametersDialog> createState() => _PromptParametersDialogState();
}

class _PromptParametersDialogState extends State<_PromptParametersDialog> {
  late final Map<String, TextEditingController> _controllers = {
    for (final name in widget.template.placeholders) name: TextEditingController(),
  };

  @override
  void dispose() {
    for (final controller in _controllers.values) {
      controller.dispose();
    }
    super.dispose();
  }

  Map<String, String> get _values => {for (final e in _controllers.entries) e.key: e.value.text};

  String? get _filled => widget.template.fill(_values);

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return widget.sheet ? _quietSheet(context) : _quietDialog(context);
    return AlertDialog(
      title: const Text('Fill in the blanks'),
      content: SingleChildScrollView(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(widget.template.text, style: TextStyle(color: context.pai.muted)),
            const SizedBox(height: PaiSpacing.md),
            for (final entry in _controllers.entries)
              Padding(
                padding: const EdgeInsets.only(bottom: PaiSpacing.sm),
                child: TextField(
                  key: Key('param-${entry.key}'),
                  controller: entry.value,
                  autofocus: entry.key == _controllers.keys.first,
                  maxLength: PromptTemplate.maxValueChars,
                  decoration: InputDecoration(labelText: entry.key, counterText: ''),
                  onChanged: (_) => setState(() {}),
                ),
              ),
          ],
        ),
      ),
      actions: [
        TextButton(onPressed: () => Navigator.of(context).pop(), child: const Text('Cancel')),
        FilledButton(
          key: const Key('param-use'),
          onPressed: _filled == null ? null : () => Navigator.of(context).pop(_filled),
          child: const Text('Use'),
        ),
      ],
    );
  }

  void _use() {
    final filled = _filled;
    if (filled != null) Navigator.of(context).pop(filled);
  }

  Widget _field(String name, TextEditingController controller, {required bool phone}) {
    final d = context.design;
    final p = context.pai;
    return TextField(
      key: Key('param-$name'),
      controller: controller,
      autofocus: name == _controllers.keys.first,
      maxLength: PromptTemplate.maxValueChars,
      onChanged: (_) => setState(() {}),
      onSubmitted: (_) => _use(),
      style: TextStyle(fontSize: phone ? 15 : 14, color: p.strong),
      cursorColor: d.accent,
      decoration: InputDecoration(
        isDense: true,
        counterText: '',
        filled: true,
        fillColor: phone ? d.raised : d.grouped,
        contentPadding: EdgeInsets.symmetric(horizontal: phone ? 14 : 12, vertical: phone ? 13 : 10),
        enabledBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(phone ? 10 : 8),
          borderSide: BorderSide(color: d.hairline),
        ),
        focusedBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(phone ? 10 : 8),
          borderSide: BorderSide(color: d.accent, width: 1.5),
        ),
      ),
    );
  }

  Widget _quietDialog(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final filled = _filled;
    return Dialog(
      backgroundColor: d.overlay,
      surfaceTintColor: Colors.transparent,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(16),
        side: BorderSide(color: d.hairline),
      ),
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 460),
        child: SingleChildScrollView(
          padding: const EdgeInsets.all(22),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text(
                'Fill in the blanks',
                style: TextStyle(fontSize: 18, fontWeight: FontWeight.w600, letterSpacing: -0.27, color: p.strong),
              ),
              const SizedBox(height: 6),
              Text(widget.template.text, style: TextStyle(fontSize: 13.5, height: 1.5, color: p.muted)),
              const SizedBox(height: 16),
              for (final entry in _controllers.entries) ...[
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        entry.key,
                        style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.muted),
                      ),
                    ),
                    Text(
                      '${entry.value.text.length} / ${PromptTemplate.maxValueChars}',
                      key: Key('param-count-${entry.key}'),
                      style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w500, color: p.faint),
                    ),
                  ],
                ),
                const SizedBox(height: 5),
                _field(entry.key, entry.value, phone: false),
                const SizedBox(height: 12),
              ],
              const SizedBox(height: 4),
              Container(
                key: const Key('param-preview'),
                padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
                decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(10)),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      'Your request',
                      style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600, color: p.faint),
                    ),
                    const SizedBox(height: 6),
                    filled != null
                        ? Text(filled, style: TextStyle(fontSize: 14, height: 1.5, color: p.strong))
                        : PromptTemplateText(widget.template),
                  ],
                ),
              ),
              const SizedBox(height: 16),
              Row(
                mainAxisAlignment: MainAxisAlignment.end,
                children: [
                  TextButton(
                    onPressed: () => Navigator.of(context).pop(),
                    style: TextButton.styleFrom(
                      foregroundColor: d.accentText,
                      minimumSize: const Size(0, 34),
                      padding: const EdgeInsets.symmetric(horizontal: 16),
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                      textStyle: Theme.of(
                        context,
                      ).textTheme.labelLarge?.copyWith(fontSize: 13.5, fontWeight: FontWeight.w600),
                    ),
                    child: const Text('Cancel'),
                  ),
                  const SizedBox(width: 8),
                  Opacity(
                    opacity: filled == null ? 0.45 : 1,
                    child: PaiPillButton(
                      key: const Key('param-use'),
                      label: 'Use',
                      height: 34,
                      radius: 8,
                      onPressed: filled == null ? null : _use,
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 10),
              Text(
                'Use puts the request in the box on Home; nothing runs until you send it.',
                textAlign: TextAlign.right,
                style: TextStyle(fontSize: 12, color: p.muted),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _quietSheet(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final filled = _filled;
    Widget button(String label, {required bool primary, VoidCallback? onPressed, Key? key}) => Expanded(
      child: Opacity(
        opacity: primary && onPressed == null ? 0.45 : 1,
        child: Material(
          key: key,
          color: primary ? d.accent : d.raised,
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(12),
            side: primary ? BorderSide.none : BorderSide(color: d.hairline),
          ),
          child: InkWell(
            onTap: onPressed,
            borderRadius: BorderRadius.circular(12),
            child: SizedBox(
              height: 50,
              child: Center(
                child: Text(
                  label,
                  style: TextStyle(fontSize: 16, fontWeight: FontWeight.w600, color: primary ? d.onAccent : p.strong),
                ),
              ),
            ),
          ),
        ),
      ),
    );
    return Padding(
      padding: EdgeInsets.only(bottom: MediaQuery.viewInsetsOf(context).bottom),
      child: SingleChildScrollView(
        padding: const EdgeInsets.fromLTRB(20, 8, 20, 30),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Center(
              child: Container(
                width: 36,
                height: 5,
                decoration: BoxDecoration(color: d.hairline, borderRadius: BorderRadius.circular(3)),
              ),
            ),
            const SizedBox(height: 20),
            Text(
              'Fill in the blanks',
              style: TextStyle(fontSize: 20, fontWeight: FontWeight.w600, letterSpacing: -0.3, color: p.strong),
            ),
            const SizedBox(height: 8),
            PromptTemplateText(widget.template, size: 15, color: p.muted, chips: false),
            for (final entry in _controllers.entries) ...[
              const SizedBox(height: 16),
              Padding(
                padding: const EdgeInsets.only(left: 4, bottom: 6),
                child: Text(
                  entry.key,
                  style: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: p.muted),
                ),
              ),
              _field(entry.key, entry.value, phone: true),
            ],
            const SizedBox(height: 16),
            Row(
              children: [
                button('Cancel', primary: false, onPressed: () => Navigator.of(context).pop()),
                const SizedBox(width: 10),
                button('Use', primary: true, onPressed: filled == null ? null : _use, key: const Key('param-use')),
              ],
            ),
          ],
        ),
      ),
    );
  }
}
