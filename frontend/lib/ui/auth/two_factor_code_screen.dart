import 'package:flutter/material.dart';

import '../../auth/auth_service.dart';
import '../../auth/two_factor.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';
import 'auth_quiet_widgets.dart';

/// The sign-in's second step (PAI-SEC-014): the 6-digit code from the authenticator app, or a recovery code. Closes
/// with true once signed in; with false when the challenge is gone (expired or too many wrong codes) or the person
/// went back, so the sign-in page asks for the password again. Nothing typed is stored.
class TwoFactorCodeScreen extends StatefulWidget {
  const TwoFactorCodeScreen({super.key, required this.auth, required this.challenge, this.remember = true});

  final AuthService auth;
  final TwoFactorChallenge challenge;
  final bool remember;

  @override
  State<TwoFactorCodeScreen> createState() => _TwoFactorCodeScreenState();
}

class _TwoFactorCodeScreenState extends State<TwoFactorCodeScreen> {
  final _code = TextEditingController();
  bool _recovery = false;
  bool _busy = false;
  String? _error;

  @override
  void dispose() {
    _code.dispose();
    super.dispose();
  }

  bool get _ready {
    final c = normalizeTwoFactorCode(_code.text);
    return _recovery ? c.replaceAll('-', '').length >= 8 : RegExp(r'^\d{6}$').hasMatch(c);
  }

  Future<void> _submit() async {
    if (_busy) return;
    if (!_ready) {
      setState(
        () => _error = _recovery ? 'Type one of your recovery codes, like ABCD-EFGH.' : 'Type the 6-digit code.',
      );
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await widget.auth.completeTwoFactor(widget.challenge, _code.text, remember: widget.remember);
      if (!mounted) return;
      Navigator.of(context).pop(true);
    } on TwoFactorException catch (e) {
      if (!mounted) return;
      if (e.restart) {
        await showDialog<void>(
          context: context,
          builder: (c) => AlertDialog(
            title: const Text('Sign in again'),
            content: Text(e.message),
            actions: [TextButton(onPressed: () => Navigator.of(c).pop(), child: const Text('OK'))],
          ),
        );
        if (mounted) Navigator.of(context).pop(false);
        return;
      }
      setState(() {
        _error = e.message;
        _code.clear();
      });
    } catch (_) {
      if (!mounted) return;
      setState(() => _error = "Couldn't reach your PAI server. Check the connection and try again.");
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  void _swap() => setState(() {
    _recovery = !_recovery;
    _code.clear();
    _error = null;
  });

  String get _title => _recovery ? 'Use a recovery code' : 'Two-step verification';
  String get _subtitle => _recovery
      ? 'Type one of the recovery codes you saved when you turned this on. Each works once.'
      : 'Open your authenticator app and type the 6-digit code for PAI${widget.challenge.email.isEmpty ? '' : ' (${widget.challenge.email})'}.';
  String get _swapLabel => _recovery ? 'Use the code from your app' : 'Use a recovery code instead';

  @override
  Widget build(BuildContext context) => context.design.brackets ? _hud(context) : _quiet(context);

  Widget _quiet(BuildContext context) {
    final phone = paiIsPhone(context);
    final p = context.pai;
    final field = TextField(
      key: const Key('two-factor-code'),
      controller: _code,
      autofocus: true,
      keyboardType: _recovery ? TextInputType.visiblePassword : TextInputType.number,
      textCapitalization: _recovery ? TextCapitalization.characters : TextCapitalization.none,
      autocorrect: false,
      maxLength: _recovery ? 11 : 7,
      autofillHints: const [AutofillHints.oneTimeCode],
      textInputAction: TextInputAction.done,
      onSubmitted: (_) => _submit(),
      onChanged: (_) => setState(() => _error = null),
      style: TextStyle(fontSize: 22, letterSpacing: _recovery ? 2 : 8, color: p.strong, fontFamily: PaiFonts.mono),
      textAlign: TextAlign.center,
      decoration: quietAuthFieldDecoration(
        context,
        hint: _recovery ? 'XXXX-XXXX' : '000000',
        boxed: true,
      ).copyWith(counterText: ''),
    );
    final body = Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      mainAxisSize: MainAxisSize.min,
      children: [
        QuietAuthBack(onTap: () => Navigator.of(context).pop(false)),
        SizedBox(height: phone ? 22 : 24),
        QuietAuthHeading(title: _title, subtitle: _subtitle),
        const SizedBox(height: 24),
        field,
        if (_error != null) ...[
          const SizedBox(height: 12),
          QuietAuthError(key: const Key('two-factor-error'), message: _error!),
        ],
        SizedBox(height: phone ? 20 : 16),
        KeyedSubtree(
          key: const Key('two-factor-submit'),
          child: QuietAuthButton(label: _busy ? 'Checking…' : 'Verify', onPressed: _busy ? null : _submit),
        ),
        const SizedBox(height: 12),
        Center(
          child: QuietAuthLink(key: const Key('two-factor-swap'), label: _swapLabel, onPressed: _busy ? null : _swap),
        ),
      ],
    );
    return QuietAuthFrame(phoneTop: 24, phoneFooter: 'The code changes every 30 seconds.', child: body);
  }

  Widget _hud(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final text = Theme.of(context).textTheme;
    return HudScaffold(
      resizeToAvoidBottomInset: true,
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.symmetric(horizontal: PaiSpacing.xl, vertical: PaiSpacing.lg),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 420),
              child: HudPanel(
                blur: true,
                padding: const EdgeInsets.all(PaiSpacing.xl),
                title: _recovery ? 'Recovery code' : 'Two-step verification',
                leadingIcon: Icons.shield_outlined,
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Text(_subtitle, style: text.bodyMedium?.copyWith(color: scheme.onSurfaceVariant)),
                    const SizedBox(height: PaiSpacing.lg),
                    HudTextField(
                      key: const Key('two-factor-code'),
                      controller: _code,
                      label: _recovery ? 'Recovery code' : '6-digit code',
                      icon: Icons.pin_outlined,
                      keyboardType: _recovery ? TextInputType.visiblePassword : TextInputType.number,
                      textInputAction: TextInputAction.done,
                      autofillHints: const [AutofillHints.oneTimeCode],
                      onSubmitted: (_) => _submit(),
                    ),
                    if (_error != null) ...[
                      const SizedBox(height: PaiSpacing.md),
                      Semantics(
                        liveRegion: true,
                        child: Text(
                          _error!,
                          key: const Key('two-factor-error'),
                          style: text.bodySmall?.copyWith(color: scheme.error),
                        ),
                      ),
                    ],
                    const SizedBox(height: PaiSpacing.xl),
                    GlowButton(
                      key: const Key('two-factor-submit'),
                      label: 'Verify',
                      icon: Icons.verified_user_outlined,
                      expanded: true,
                      loading: _busy,
                      onPressed: _busy ? null : _submit,
                    ),
                    const SizedBox(height: PaiSpacing.sm),
                    TextButton(
                      key: const Key('two-factor-swap'),
                      onPressed: _busy ? null : _swap,
                      child: Text(_swapLabel),
                    ),
                    TextButton(
                      onPressed: _busy ? null : () => Navigator.of(context).pop(false),
                      child: const Text('Back to sign in'),
                    ),
                  ],
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}
