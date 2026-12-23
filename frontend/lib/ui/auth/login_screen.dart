import 'package:flutter/material.dart';

import '../../auth/auth_service.dart';
import '../../auth/registration.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';
import 'auth_quiet_widgets.dart';
import 'forgot_password_screen.dart';
import 'server_picker_screen.dart';
import 'two_factor_code_screen.dart';

part 'login_quiet.dart';

/// Under the sign-up form while the server holds new accounts for an administrator.
const _approvalHint = 'New accounts are approved by an administrator.';

class LoginScreen extends StatefulWidget {
  final AuthService auth;
  final VoidCallback onAuthenticated;

  /// Plain-words note shown above the form (for example why the user was just signed out).
  final String? notice;

  /// The "PAI server" editor, shown under the form so a wrong address can be fixed before signing in.
  final Widget? serverSection;

  /// Quiet look: "Change" opens "Choose your server", which applies an address through this (the app's server
  /// switch). Without it "Change" opens [serverSection] under the row instead.
  final Future<void> Function(String url)? onConnectServer;

  /// Addresses used before, for "Choose your server".
  final List<String> recentServers;

  /// Called after an account was created, before [onAuthenticated], with the name typed on the quiet sign-up page
  /// (may be empty): the app saves it as the display name and shows the welcome page once.
  final ValueChanged<String>? onRegistered;

  const LoginScreen({
    super.key,
    required this.auth,
    required this.onAuthenticated,
    this.notice,
    this.serverSection,
    this.onConnectServer,
    this.recentServers = const [],
    this.onRegistered,
  });

  @override
  State<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends State<LoginScreen> {
  final _email = TextEditingController();
  final _password = TextEditingController();

  /// Quiet sign-up's "Name" (optional; saved as the display name after the account exists).
  final _name = TextEditingController();

  /// Sign-up's invite code (optional unless the server is invite-only).
  final _invite = TextEditingController();

  bool _busy = false;
  bool _isRegistering = false;
  String? _error;

  // Quiet look: the password shown in plain text, and the server editor opened under its row.
  bool _showPassword = false;
  bool _serverOpen = false;

  // Quiet look: "Keep me signed in" (unticked = this run only), and the note after a password reset.
  bool _remember = true;
  String? _resetNotice;

  /// How the server lets new accounts in, read once when the sign-up form first opens (null = unknown: the invite
  /// field stays optional). [_modeAsked] keeps it to one request.
  RegistrationMode? _registrationMode;
  bool _modeAsked = false;

  /// Shown after a sign-up the server holds for an administrator (the form is back in sign-in mode).
  String? _approvalNotice;

  void _set(VoidCallback change) => setState(change);

  @override
  void dispose() {
    _email.dispose();
    _password.dispose();
    _name.dispose();
    _invite.dispose();
    super.dispose();
  }

  Future<void> _submit() async {
    final email = _email.text.trim();
    final password = _password.text;
    if (email.isEmpty || password.isEmpty) {
      setState(() => _error = 'Email and password are required.');
      return;
    }
    if (_isRegistering && !context.design.brackets && password.length < ForgotPasswordScreen.minPasswordLength) {
      setState(() => _error = 'Use at least ${ForgotPasswordScreen.minPasswordLength} characters for your password.');
      return;
    }
    final invite = normalizeInviteCode(_invite.text);
    if (_isRegistering && invite == null && (_registrationMode?.requiresInvite ?? false)) {
      setState(() => _error = AuthService.inviteCodeNeeded);
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
      _approvalNotice = null;
    });

    try {
      if (_isRegistering) {
        final pending = await widget.auth.register(email, password, inviteCode: invite);
        if (pending != null) {
          // Created but not signed in: back to sign-in with the e-mail kept, until an administrator approves it.
          if (!mounted) return;
          setState(() {
            _isRegistering = false;
            if (pending.email.isNotEmpty) _email.text = pending.email;
            _password.clear();
            _invite.clear();
            _approvalNotice = AuthService.accountCreatedPending;
          });
          return;
        }
        widget.onRegistered?.call(_name.text.trim());
      } else {
        final challenge = await widget.auth.login(email, password, remember: _remember);
        if (challenge != null) {
          // Two-step verification is on: the code page signs in, or comes back to ask for the password again.
          if (!mounted) return;
          final signedIn = await Navigator.of(context).push<bool>(
            MaterialPageRoute(
              builder: (_) => TwoFactorCodeScreen(auth: widget.auth, challenge: challenge, remember: _remember),
            ),
          );
          if (!mounted) return;
          _password.clear();
          if (signedIn != true) return;
        }
      }
      if (!mounted) return;
      widget.onAuthenticated();
    } catch (e) {
      if (!mounted) return;
      setState(() => _error = e.toString());
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _quietBuild(context);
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
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Center(child: ArcReactorOrb(state: _busy ? OrbState.thinking : OrbState.idle, size: 148)),
                  const SizedBox(height: PaiSpacing.lg),
                  Text(
                    'PERSONAL AI',
                    textAlign: TextAlign.center,
                    style: text.displaySmall?.copyWith(color: scheme.primary, letterSpacing: 6),
                  ),
                  const SizedBox(height: PaiSpacing.xs),
                  Text(
                    _isRegistering ? 'CREATE YOUR ACCOUNT' : 'SECURE ACCESS',
                    textAlign: TextAlign.center,
                    style: text.labelMedium?.copyWith(color: scheme.onSurfaceVariant, letterSpacing: 4),
                  ),
                  if (widget.notice != null) ...[
                    const SizedBox(height: PaiSpacing.lg),
                    Container(
                      key: const Key('login-notice'),
                      padding: const EdgeInsets.all(PaiSpacing.md),
                      decoration: BoxDecoration(
                        color: scheme.tertiaryContainer.withValues(alpha: 0.5),
                        borderRadius: BorderRadius.circular(PaiRadii.sm),
                      ),
                      child: Text(widget.notice!, style: text.bodySmall),
                    ),
                  ],
                  if (_approvalNotice != null) ...[
                    const SizedBox(height: PaiSpacing.lg),
                    Semantics(
                      liveRegion: true,
                      child: Container(
                        key: const Key('login-approval-notice'),
                        padding: const EdgeInsets.all(PaiSpacing.md),
                        decoration: BoxDecoration(
                          color: scheme.primaryContainer.withValues(alpha: 0.5),
                          borderRadius: BorderRadius.circular(PaiRadii.sm),
                        ),
                        child: Text(_approvalNotice!, style: text.bodySmall),
                      ),
                    ),
                  ],
                  const SizedBox(height: PaiSpacing.xl),
                  HudPanel(
                    blur: true,
                    padding: const EdgeInsets.all(PaiSpacing.xl),
                    title: _isRegistering ? 'Register' : 'Sign in',
                    leadingIcon: Icons.lock_outline,
                    child: Column(
                      mainAxisSize: MainAxisSize.min,
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: [
                        HudTextField(
                          controller: _email,
                          label: 'Email',
                          icon: Icons.alternate_email,
                          keyboardType: TextInputType.emailAddress,
                          textInputAction: TextInputAction.next,
                          autofillHints: const [AutofillHints.email],
                        ),
                        const SizedBox(height: PaiSpacing.md),
                        HudTextField(
                          controller: _password,
                          label: 'Password',
                          icon: Icons.key_outlined,
                          obscureText: true,
                          textInputAction: TextInputAction.done,
                          autofillHints: const [AutofillHints.password],
                          onSubmitted: (_) => _submit(),
                        ),
                        if (_isRegistering) ...[
                          const SizedBox(height: PaiSpacing.md),
                          HudTextField(
                            key: const Key('login-invite'),
                            controller: _invite,
                            label: _inviteLabel,
                            icon: Icons.confirmation_number_outlined,
                            textInputAction: TextInputAction.done,
                            onSubmitted: (_) => _submit(),
                          ),
                          if (_registrationMode?.needsApproval ?? false) ...[
                            const SizedBox(height: PaiSpacing.sm),
                            Text(
                              _approvalHint,
                              key: const Key('login-approval-hint'),
                              style: text.bodySmall?.copyWith(color: scheme.onSurfaceVariant),
                            ),
                          ],
                        ],
                        if (_error != null) ...[
                          const SizedBox(height: PaiSpacing.md),
                          Semantics(
                            liveRegion: true,
                            child: Container(
                              padding: const EdgeInsets.all(PaiSpacing.md),
                              decoration: BoxDecoration(
                                color: scheme.error.withValues(alpha: 0.10),
                                borderRadius: BorderRadius.circular(PaiRadii.sm),
                                border: Border.all(color: scheme.error.withValues(alpha: 0.5)),
                              ),
                              child: Row(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Icon(Icons.error_outline, size: 18, color: scheme.error),
                                  const SizedBox(width: 8),
                                  Expanded(
                                    child: Text(_error!, style: text.bodySmall?.copyWith(color: scheme.onSurface)),
                                  ),
                                ],
                              ),
                            ),
                          ),
                        ],
                        const SizedBox(height: PaiSpacing.xl),
                        GlowButton(
                          label: _isRegistering ? 'Create account' : 'Sign in',
                          icon: _isRegistering ? Icons.person_add_alt_1 : Icons.login_rounded,
                          expanded: true,
                          loading: _busy,
                          onPressed: _busy ? null : _submit,
                        ),
                      ],
                    ),
                  ),
                  const SizedBox(height: PaiSpacing.md),
                  TextButton(
                    onPressed: _busy ? null : _toggleRegistering,
                    child: Text(
                      _isRegistering ? 'Already have an account? Sign in' : "Don't have an account? Register",
                      textAlign: TextAlign.center,
                    ),
                  ),
                  if (widget.serverSection != null)
                    Theme(
                      data: Theme.of(context).copyWith(dividerColor: Colors.transparent),
                      child: ExpansionTile(
                        key: const Key('login-server-tile'),
                        tilePadding: EdgeInsets.zero,
                        leading: const Icon(Icons.dns_outlined, size: 18),
                        title: Text('PAI server', style: text.labelLarge),
                        childrenPadding: EdgeInsets.zero,
                        children: [widget.serverSection!],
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
