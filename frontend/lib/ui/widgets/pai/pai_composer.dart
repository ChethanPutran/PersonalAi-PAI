import 'package:flutter/material.dart';

import '../../theme/theme.dart';
import '../hud/glow_button.dart';

/// The request input: where the user tells PAI what to do (Home, and later the Assistant).
///
/// Quiet look: one raised, rounded surface holding the text and, inside it, the extra [actions] and a round send
/// button that lights up (accent) once there is something to send; the surface gains an accent ring while focused.
/// HUD look: the original row (field with a chevron, then ringed icon buttons), unchanged.
class PaiComposer extends StatefulWidget {
  /// Creates a composer around [controller]; [onSubmit] runs on send (button or keyboard).
  const PaiComposer({
    super.key,
    required this.controller,
    required this.onSubmit,
    this.hint = 'What would you like me to do?',
    this.actions = const [],
    this.fieldKey,
    this.sendKey,
    this.autofocus = false,
  });

  final TextEditingController controller;
  final VoidCallback onSubmit;
  final String hint;

  /// Extra buttons shown before send (e.g. save, attach); use [HudIconButton]s so both looks fit.
  final List<Widget> actions;

  /// Keys of the text field and the send button (tests and focus handling find them by key).
  final Key? fieldKey;
  final Key? sendKey;
  final bool autofocus;

  @override
  State<PaiComposer> createState() => _PaiComposerState();
}

class _PaiComposerState extends State<PaiComposer> {
  final _focus = FocusNode();
  bool _focused = false;

  @override
  void initState() {
    super.initState();
    _focus.addListener(_onFocus);
    widget.controller.addListener(_onText);
  }

  @override
  void didUpdateWidget(PaiComposer old) {
    super.didUpdateWidget(old);
    if (old.controller != widget.controller) {
      old.controller.removeListener(_onText);
      widget.controller.addListener(_onText);
    }
  }

  @override
  void dispose() {
    widget.controller.removeListener(_onText);
    _focus
      ..removeListener(_onFocus)
      ..dispose();
    super.dispose();
  }

  void _onFocus() => setState(() => _focused = _focus.hasFocus);
  void _onText() => setState(() {});

  bool get _hasText => widget.controller.text.trim().isNotEmpty;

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

  Widget _quiet(BuildContext context, PaiDesign design) {
    final text = Theme.of(context).textTheme;
    final ready = _hasText;
    final radius = BorderRadius.circular(design.sheetRadius);
    return AnimatedContainer(
      duration: PaiMotion.durationOf(context, PaiMotion.quick),
      curve: PaiMotion.standard,
      decoration: BoxDecoration(
        color: design.raised,
        borderRadius: radius,
        border: Border.all(
          color: _focused ? design.accent.withValues(alpha: 0.65) : design.hairlineStrong,
          width: _focused ? 1.5 : 1,
        ),
        boxShadow: [
          ...design.raisedShadow,
          if (_focused) BoxShadow(color: design.accent.withValues(alpha: 0.14), blurRadius: 0, spreadRadius: 4),
        ],
      ),
      padding: const EdgeInsets.fromLTRB(PaiSpacing.lg, PaiSpacing.xs, PaiSpacing.sm, PaiSpacing.xs),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.end,
        children: [
          Expanded(
            child: Padding(
              padding: const EdgeInsets.symmetric(vertical: PaiSpacing.sm),
              child: TextField(
                key: widget.fieldKey,
                controller: widget.controller,
                focusNode: _focus,
                autofocus: widget.autofocus,
                minLines: 1,
                maxLines: 5,
                textInputAction: TextInputAction.send,
                onSubmitted: (_) => widget.onSubmit(),
                style: text.bodyLarge,
                decoration: InputDecoration(
                  hintText: widget.hint,
                  hintStyle: text.bodyLarge?.copyWith(color: context.pai.faint),
                  filled: false,
                  isCollapsed: true,
                  contentPadding: const EdgeInsets.symmetric(vertical: 10),
                  border: InputBorder.none,
                  enabledBorder: InputBorder.none,
                  focusedBorder: InputBorder.none,
                ),
              ),
            ),
          ),
          ...widget.actions,
          const SizedBox(width: PaiSpacing.xs),
          Padding(
            padding: const EdgeInsets.only(bottom: 2),
            child: _SendButton(key: widget.sendKey, ready: ready, onPressed: widget.onSubmit),
          ),
        ],
      ),
    );
  }
}

/// Round send button of the quiet composer: accent and full strength once there is text, quiet otherwise. Always
/// tappable (an empty send is ignored by the caller) so the button never feels broken.
class _SendButton extends StatelessWidget {
  const _SendButton({super.key, required this.ready, required this.onPressed});
  final bool ready;
  final VoidCallback onPressed;

  @override
  Widget build(BuildContext context) {
    final design = context.design;
    final duration = PaiMotion.durationOf(context, PaiMotion.quick);
    return Tooltip(
      message: 'Send',
      child: Semantics(
        button: true,
        label: 'Send',
        excludeSemantics: true,
        child: SizedBox(
          width: kMinTouch,
          height: kMinTouch,
          child: Center(
            child: AnimatedContainer(
              duration: duration,
              curve: PaiMotion.standard,
              width: 40,
              height: 40,
              decoration: BoxDecoration(
                shape: BoxShape.circle,
                color: ready ? design.accent : design.overlay,
                boxShadow: ready
                    ? [
                        BoxShadow(
                          color: design.accent.withValues(alpha: 0.3),
                          blurRadius: 12,
                          offset: const Offset(0, 3),
                        ),
                      ]
                    : null,
              ),
              child: Material(
                type: MaterialType.transparency,
                child: InkWell(
                  customBorder: const CircleBorder(),
                  onTap: onPressed,
                  child: AnimatedSwitcher(
                    duration: duration,
                    child: Icon(
                      Icons.arrow_upward_rounded,
                      key: ValueKey(ready),
                      size: 20,
                      color: ready ? design.onAccent : context.pai.faint,
                    ),
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}
