import 'package:flutter/material.dart';

import '../../theme/theme.dart';
import '../hud/glow_button.dart';
import 'pai_glyphs.dart';
import 'pai_list.dart';

/// The request input: where the user tells PAI what to do (Home, and later the Assistant).
///
/// Quiet look (the reviewed mockups): a raised card with the text on top and a row of tools under it, the round
/// accent send button at the right; an accent ring while focused.
/// HUD look: the original row (field with a chevron, then ringed icon buttons), unchanged.
class PaiComposer extends StatefulWidget {
  /// Creates a composer around [controller]; [onSubmit] runs on send (button or keyboard).
  const PaiComposer({
    super.key,
    required this.controller,
    required this.onSubmit,
    this.hint = 'What would you like me to do?',
    this.actions = const [],
    this.leading = const [],
    this.fieldKey,
    this.sendKey,
    this.autofocus = false,
    this.focusNode,
    this.minLines = 2,
  });

  final TextEditingController controller;
  final VoidCallback onSubmit;
  final String hint;

  /// Extra buttons shown before send (e.g. save, speak); use [HudIconButton]s or [PaiIconButton]s.
  final List<Widget> actions;

  /// Quiet look: tools at the left of the row under the text (attach, a device chip); the HUD look ignores them.
  final List<Widget> leading;

  /// Keys of the text field and the send button (tests and focus handling find them by key).
  final Key? fieldKey;
  final Key? sendKey;
  final bool autofocus;

  /// Focus of the text field, for a screen that moves the cursor into it (New request); default: its own.
  final FocusNode? focusNode;

  /// Quiet look: lines the field shows while empty (Home asks for a request: 2; a reply in a conversation: 1).
  final int minLines;

  @override
  State<PaiComposer> createState() => _PaiComposerState();
}

class _PaiComposerState extends State<PaiComposer> {
  FocusNode? _own;
  FocusNode get _focus => widget.focusNode ?? (_own ??= FocusNode());
  bool _focused = false;

  @override
  void initState() {
    super.initState();
    _focus.addListener(_onFocus);
  }

  @override
  void dispose() {
    _focus.removeListener(_onFocus);
    _own?.dispose();
    super.dispose();
  }

  void _onFocus() => setState(() => _focused = _focus.hasFocus);

  @override
  Widget build(BuildContext context) {
    final design = context.design;
    return design.brackets ? _hud(context) : _quiet(context, design);
  }

  Widget _hud(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return Row(
      children: [
        Expanded(
          child: TextField(
            key: widget.fieldKey,
            controller: widget.controller,
            focusNode: _focus,
            autofocus: widget.autofocus,
            textInputAction: TextInputAction.send,
            onSubmitted: (_) => widget.onSubmit(),
            style: Theme.of(context).textTheme.bodyLarge,
            decoration: InputDecoration(
              hintText: widget.hint,
              prefixIcon: Icon(Icons.chevron_right, color: scheme.primary),
            ),
          ),
        ),
        const SizedBox(width: PaiSpacing.sm),
        for (final action in widget.actions) ...[action, const SizedBox(width: PaiSpacing.sm)],
        HudIconButton(
          key: widget.sendKey,
          tooltip: 'Send',
          icon: Icons.arrow_upward_rounded,
          onPressed: widget.onSubmit,
        ),
      ],
    );
  }

  /// The mockups' composer: a raised card (radius 16, 18 on phones) with the text on top and, under it, the
  /// [leading] tools at the left and the [actions] and a round accent send button at the right.
  Widget _quiet(BuildContext context, PaiDesign design) {
    final p = context.pai;
    final phone = MediaQuery.sizeOf(context).width < PaiBreakpoints.tablet;
    final radius = BorderRadius.circular(phone ? 18 : 16);
    return AnimatedContainer(
      duration: PaiMotion.durationOf(context, PaiMotion.quick),
      curve: PaiMotion.standard,
      decoration: BoxDecoration(
        color: design.raised,
        borderRadius: radius,
        border: Border.all(color: _focused ? design.accent.withValues(alpha: 0.6) : design.hairline),
        boxShadow: [
          ...design.raisedShadow,
          if (_focused) BoxShadow(color: design.accent.withValues(alpha: 0.12), spreadRadius: 3),
        ],
      ),
      padding: phone ? const EdgeInsets.fromLTRB(14, 14, 14, 10) : const EdgeInsets.fromLTRB(16, 16, 16, 12),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Padding(
            padding: EdgeInsets.symmetric(horizontal: phone ? 2 : 4, vertical: 2),
            child: TextField(
              key: widget.fieldKey,
              controller: widget.controller,
              focusNode: _focus,
              autofocus: widget.autofocus,
              minLines: widget.minLines,
              maxLines: 6,
              textInputAction: TextInputAction.send,
              onSubmitted: (_) => widget.onSubmit(),
              style: TextStyle(fontSize: 16, height: 1.4, color: p.strong),
              decoration: InputDecoration(
                hintText: widget.hint,
                hintStyle: TextStyle(fontSize: 16, height: 1.4, color: p.faint),
                filled: false,
                isCollapsed: true,
                contentPadding: EdgeInsets.zero, // not the theme's field padding
                border: InputBorder.none,
                enabledBorder: InputBorder.none,
                focusedBorder: InputBorder.none,
              ),
            ),
          ),
          SizedBox(height: phone ? 8 : 10),
          Row(
            children: [
              for (final tool in widget.leading) ...[tool, SizedBox(width: phone ? 4 : 6)],
              const Spacer(),
              for (final action in widget.actions) ...[action, SizedBox(width: phone ? 4 : 6)],
              _SendButton(key: widget.sendKey, size: phone ? 36 : 32, onPressed: widget.onSubmit),
            ],
          ),
        ],
      ),
    );
  }
}

/// Round accent send button of the quiet composer (32 px, 36 px on phones), with a 44 px tap area. An empty send is
/// ignored by the caller, so the button is always enabled and never looks broken.
class _SendButton extends StatelessWidget {
  const _SendButton({super.key, required this.size, required this.onPressed});
  final double size;
  final VoidCallback onPressed;

  @override
  Widget build(BuildContext context) => PaiIconButton(
    glyph: PaiGlyphs.send,
    tooltip: 'Send',
    onPressed: onPressed,
    size: size,
    filled: true,
    iconSize: 16,
  );
}
