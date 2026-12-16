import 'package:flutter/material.dart';

import '../../auth/auth_service.dart';
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';
import 'auth_quiet_widgets.dart';

/// "Reset your password" (boards ForgotPassword and PhoneForgotPassword, PAI-FE-011). PAI sends no e-mail: the
/// owner decided an ADMIN makes a one-time reset code for the account (admin panel, Users) and hands it over; here
/// the person types their e-mail, that code and a new password ([AuthService.resetPassword]). Nobody is signed in
/// by it: on success the page closes with the e-mail, and the sign-in page says the password was changed.
class ForgotPasswordScreen extends StatefulWidget {
  const ForgotPasswordScreen({super.key, required this.auth, this.email = ''});

  final AuthService auth;

  /// What was typed on the sign-in page, so it need not be typed twice.
  final String email;

  /// Shortest password the server accepts (`RegisterRequest.password`, min_length 8).
  static const minPasswordLength = 8;

  @override
  State<ForgotPasswordScreen> createState() => _ForgotPasswordScreenState();
}

class _ForgotPasswordScreenState extends State<ForgotPasswordScreen> {
  late final _email = TextEditingController(text: widget.email);
  final _code = TextEditingController();
  final _password = TextEditingController();
  final _confirm = TextEditingController();
  bool _busy = false;
  bool _show = false;
  String? _error;

  @override
  void dispose() {
    _email.dispose();
    _code.dispose();
    _password.dispose();
    _confirm.dispose();
    super.dispose();
  }

  /// What is wrong with the form before anything is sent, or null.
  String? _check() {
    if (_email.text.trim().isEmpty || _code.text.trim().isEmpty) {
      return 'Enter your email and the reset code from your admin.';
    }
    if (_password.text.length < ForgotPasswordScreen.minPasswordLength) {
      return 'Use at least ${ForgotPasswordScreen.minPasswordLength} characters for the new password.';
    }
    if (_password.text != _confirm.text) return "The two passwords don't match.";
    return null;
  }

  Future<void> _submit() async {
    final problem = _check();
    if (problem != null) {
      setState(() => _error = problem);
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
    });
    final email = _email.text.trim();
    try {
      await widget.auth.resetPassword(email: email, code: _code.text.trim(), newPassword: _password.text);
      if (!mounted) return;
      Navigator.of(context).pop(email);
    } on AuthException catch (e) {
      if (!mounted) return;
      setState(() => _error = e.message);
    } catch (_) {
      if (!mounted) return;
      setState(() => _error = "Couldn't reach your PAI server. Check the connection and try again.");
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final phone = paiIsPhone(context);
    final p = context.pai;
    TextField field(
      Key key,
      TextEditingController c, {
      String? hint,
      bool secret = false,
      TextInputType? type,
      Iterable<String>? autofill,
      bool last = false,
    }) => TextField(
      key: key,
      controller: c,
      obscureText: secret && !_show,
      keyboardType: type,
      autocorrect: false,
      autofillHints: autofill,
      textInputAction: last ? TextInputAction.done : TextInputAction.next,
      onSubmitted: last ? (_) => _submit() : null,
      style: TextStyle(fontSize: 15.5, color: p.strong),
      decoration: quietAuthFieldDecoration(context, hint: hint, boxed: !phone),
    );

    final body = Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      mainAxisSize: MainAxisSize.min,
      children: [
        QuietAuthBack(onTap: () => Navigator.of(context).maybePop()),
        SizedBox(height: phone ? 22 : 24),
        const QuietAuthHeading(
          title: 'Reset your password',
          subtitle: 'Ask your admin for a reset code, then choose a new password.',
        ),
        const SizedBox(height: 24),
        QuietAuthFields(
          fields: [
            (
              'Email',
              field(
                const Key('reset-email'),
                _email,
                hint: 'you@example.com',
                type: TextInputType.emailAddress,
                autofill: const [AutofillHints.email],
              ),
            ),
            ('Reset code', field(const Key('reset-code'), _code, hint: 'From your admin')),
            (
              'New password',
              field(
                const Key('reset-password'),
                _password,
                hint: 'At least ${ForgotPasswordScreen.minPasswordLength} characters',
                secret: true,
                autofill: const [AutofillHints.newPassword],
              ),
            ),
            ('Confirm new password', field(const Key('reset-confirm'), _confirm, secret: true, last: true)),
          ],
        ),
        Align(
          alignment: Alignment.centerLeft,
          child: QuietAuthLink(
            key: const Key('reset-show'),
            label: _show ? 'Hide passwords' : 'Show passwords',
            onPressed: () => setState(() => _show = !_show),
          ),
        ),
        if (_error != null) ...[
          const SizedBox(height: 8),
          QuietAuthError(key: const Key('reset-error'), message: _error!),
        ],
        SizedBox(height: phone ? 20 : 16),
        KeyedSubtree(
          key: const Key('reset-submit'),
          child: QuietAuthButton(label: _busy ? 'Saving…' : 'Set new password', onPressed: _busy ? null : _submit),
        ),
      ],
    );
    return QuietAuthFrame(phoneTop: 24, child: body);
  }
}
