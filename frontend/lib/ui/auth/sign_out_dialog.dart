import 'package:flutter/material.dart';

import '../theme/theme.dart';
import '../widgets/pai/pai.dart';

/// "Sign out of PAI?" in the quiet look (boards SignOut and PhoneSignOut, PAI-FE-011): a centred dialog with the
/// red sign-out mark on desktop, a sheet from the bottom on a phone. Signing out ends the session on THIS device
/// only (the app forgets its token); other devices and running tasks are untouched, which is what the words say.
/// Returns true when the person chose Sign out.
Future<bool> confirmQuietSignOut(BuildContext context) async {
  final phone = paiIsPhone(context);
  final ok = phone
      ? await showModalBottomSheet<bool>(
          context: context,
          backgroundColor: Colors.transparent,
          barrierColor: Colors.black.withValues(alpha: 0.38),
          isScrollControlled: true,
          showDragHandle: false,
          builder: (_) => const _SignOutSheet(),
        )
      : await showDialog<bool>(
          context: context,
          barrierColor: Colors.black.withValues(alpha: 0.38),
          builder: (_) => const _SignOutDialog(),
        );
  return ok == true;
}

class _SignOutButton extends StatelessWidget {
  const _SignOutButton({
    required this.label,
    required this.danger,
    required this.onTap,
    required this.height,
    required this.radius,
    this.buttonKey,
  });

  final String label;
  final bool danger;
  final VoidCallback onTap;
  final double height;
  final double radius;
  final Key? buttonKey;

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    final d = context.design;
    // The board's red is a deeper one than the error text, so white reads on it in both looks.
    final bg = danger ? const Color(0xFFB91C1C) : d.field;
    return Semantics(
      button: true,
      label: label,
      excludeSemantics: true,
      child: Material(
        color: bg,
        borderRadius: BorderRadius.circular(radius),
        child: InkWell(
          key: buttonKey,
          onTap: onTap,
          borderRadius: BorderRadius.circular(radius),
          child: Container(
            height: height,
            padding: const EdgeInsets.symmetric(horizontal: 16),
            alignment: Alignment.center,
            child: Text(
              label,
              style: TextStyle(
                fontSize: height > 44 ? 16 : 14,
                fontWeight: FontWeight.w600,
                color: danger ? Colors.white : p.strong,
              ),
            ),
          ),
        ),
      ),
    );
  }
}

const _desktopWords =
    'You will be signed out on this computer only. Your other devices stay signed in, and your tasks keep running.';
const _phoneWords = 'You will be signed out on this phone only. Your other devices stay signed in.';

class _SignOutDialog extends StatelessWidget {
  const _SignOutDialog();

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return Dialog(
      backgroundColor: d.raised,
      surfaceTintColor: Colors.transparent,
      insetPadding: const EdgeInsets.all(24),
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(16),
        side: BorderSide(color: d.hairline),
      ),
      child: ConstrainedBox(
        key: const Key('sign-out-dialog'),
        constraints: const BoxConstraints(maxWidth: 400),
        child: Padding(
          padding: const EdgeInsets.fromLTRB(24, 24, 24, 24),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Container(
                width: 44,
                height: 44,
                alignment: Alignment.center,
                decoration: BoxDecoration(color: const Color(0xFFB91C1C), borderRadius: BorderRadius.circular(12)),
                child: const PaiIcon(PaiGlyphs.signOut, size: 22, color: Colors.white),
              ),
              const SizedBox(height: 16),
              Text(
                'Sign out of PAI?',
                style: TextStyle(fontSize: 20, fontWeight: FontWeight.w700, letterSpacing: -0.4, color: p.strong),
              ),
              const SizedBox(height: 6),
              Text(_desktopWords, style: TextStyle(fontSize: 14.5, height: 1.45, color: p.muted)),
              const SizedBox(height: 18),
              Row(
                mainAxisAlignment: MainAxisAlignment.end,
                children: [
                  _SignOutButton(
                    buttonKey: const Key('sign-out-cancel'),
                    label: 'Cancel',
                    danger: false,
                    height: 38,
                    radius: 10,
                    onTap: () => Navigator.pop(context, false),
                  ),
                  const SizedBox(width: 10),
                  _SignOutButton(
                    buttonKey: const Key('sign-out-confirm'),
                    label: 'Sign out',
                    danger: true,
                    height: 38,
                    radius: 10,
                    onTap: () => Navigator.pop(context, true),
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _SignOutSheet extends StatelessWidget {
  const _SignOutSheet();

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return SafeArea(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(12, 0, 12, 28),
        child: Container(
          key: const Key('sign-out-dialog'),
          padding: const EdgeInsets.fromLTRB(21, 26, 21, 21),
          decoration: BoxDecoration(
            color: d.raised,
            borderRadius: BorderRadius.circular(22),
            border: Border.all(color: d.hairline),
          ),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text(
                'Sign out of PAI?',
                textAlign: TextAlign.center,
                style: TextStyle(fontSize: 19, fontWeight: FontWeight.w700, letterSpacing: -0.3, color: p.strong),
              ),
              const SizedBox(height: 8),
              Text(
                _phoneWords,
                textAlign: TextAlign.center,
                style: TextStyle(fontSize: 14.5, height: 1.45, color: p.muted),
              ),
              const SizedBox(height: 20),
              _SignOutButton(
                buttonKey: const Key('sign-out-confirm'),
                label: 'Sign out',
                danger: true,
                height: 52,
                radius: 14,
                onTap: () => Navigator.pop(context, true),
              ),
              const SizedBox(height: 8),
              _SignOutButton(
                buttonKey: const Key('sign-out-cancel'),
                label: 'Cancel',
                danger: false,
                height: 52,
                radius: 14,
                onTap: () => Navigator.pop(context, false),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
