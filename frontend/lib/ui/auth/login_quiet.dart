part of 'login_screen.dart';

// The quiet look's sign-in and sign-up (boards SignIn, PhoneSignIn, SignUp, PhoneSignUp, PAI-FE-011): on desktop
// what PAI is on the left and the form on the right; on a phone the mark, the server row, the fields in one card
// and the button. Signing in and registering are the HUD screen's; "Change" opens "Choose your server", "Forgot
// password?" the admin-code reset. Nothing here stores what is typed.

extension _QuietLogin on _LoginScreenState {
  Future<void> _openServerPicker() async {
    final connect = widget.onConnectServer;
    if (connect == null) {
      _set(() => _serverOpen = !_serverOpen);
      return;
    }
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) =>
            ServerPickerScreen(currentUrl: widget.auth.baseUrl, recent: widget.recentServers, onConnect: connect),
      ),
    );
  }

  Future<void> _openForgotPassword() async {
    final email = await Navigator.of(context).push<String>(
      MaterialPageRoute(
        builder: (_) => ForgotPasswordScreen(auth: widget.auth, email: _email.text.trim()),
      ),
    );
    if (!mounted || email == null) return;
    _set(() {
      _email.text = email;
      _password.clear();
      _error = null;
      // The server also ended the account's older sessions, so other devices will ask to sign in again.
      _resetNotice =
          'Password changed. Sign in with your new password. Your other devices will ask you to sign in again.';
    });
  }

  void _toggleRegistering() {
    _set(() {
      _isRegistering = !_isRegistering;
      _error = null;
      _resetNotice = null;
      _approvalNotice = null;
    });
    if (_isRegistering && !_modeAsked) {
      _modeAsked = true;
      // Only labels the invite field; the form never waits for it, and a failure keeps the field optional.
      widget.auth.registrationMode().then((mode) {
        if (mounted && mode != null) _set(() => _registrationMode = mode);
      });
    }
  }

  /// "Invite code" when the server needs one, else "Invite code (optional)".
  String get _inviteLabel => (_registrationMode?.requiresInvite ?? false) ? 'Invite code' : 'Invite code (optional)';

  Widget _quietBuild(BuildContext context) {
    final phone = paiIsPhone(context);
    return QuietAuthFrame(
      phoneFooter: _isRegistering
          ? 'Your account stays on this phone and your PAI server.'
          : 'Your sign-in stays on this phone and your PAI server.',
      phoneTop: _isRegistering ? 72 : 96,
      child: _quietForm(context, phone: phone),
    );
  }

  Widget _quietForm(BuildContext context, {required bool phone}) {
    final d = context.design;
    final p = context.pai;
    final registering = _isRegistering;
    final title = registering ? 'Create your account' : 'Sign in to PAI';
    final subtitle = registering
        ? 'One account for PAI on all your devices.'
        : phone
        ? 'Your personal assistant, across all your devices.'
        : 'Use the account your PAI server knows you by.';

    final server = QuietAuthServerCard(
      url: widget.auth.baseUrl,
      changeLabel: _serverOpen ? 'Done' : 'Change',
      onChange: widget.onConnectServer != null || widget.serverSection != null ? _openServerPicker : null,
    );

    final eye = IconButton(
      key: const Key('login-show-password'),
      tooltip: _showPassword ? 'Hide password' : 'Show password',
      onPressed: () => _set(() => _showPassword = !_showPassword),
      padding: EdgeInsets.zero,
      constraints: BoxConstraints(minWidth: phone ? 36 : 52, minHeight: phone ? 24 : 32),
      visualDensity: VisualDensity.compact,
      icon: phone
          ? PaiIcon(PaiGlyphs.eye, size: 20, color: p.muted)
          : Text(
              _showPassword ? 'Hide' : 'Show',
              style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: p.muted),
            ),
    );
    final name = TextField(
      key: const Key('login-name'),
      controller: _name,
      textCapitalization: TextCapitalization.words,
      textInputAction: TextInputAction.next,
      autofillHints: const [AutofillHints.name],
      style: TextStyle(fontSize: 15.5, color: p.strong),
      decoration: quietAuthFieldDecoration(context, hint: 'Your name', boxed: !phone),
    );
    final email = TextField(
      key: const Key('login-email'),
      controller: _email,
      keyboardType: TextInputType.emailAddress,
      textInputAction: TextInputAction.next,
      autofillHints: const [AutofillHints.email],
      style: TextStyle(fontSize: 15.5, color: p.strong),
      decoration: quietAuthFieldDecoration(context, hint: 'you@example.com', boxed: !phone),
    );
    final password = TextField(
      key: const Key('login-password'),
      controller: _password,
      obscureText: !_showPassword,
      textInputAction: TextInputAction.done,
      autofillHints: [registering ? AutofillHints.newPassword : AutofillHints.password],
      onSubmitted: (_) => _submit(),
      style: TextStyle(fontSize: 15.5, color: p.strong),
      decoration: quietAuthFieldDecoration(
        context,
        hint: registering ? 'At least ${ForgotPasswordScreen.minPasswordLength} characters' : null,
        suffix: eye,
        boxed: !phone,
      ),
    );

    final invite = TextField(
      key: const Key('login-invite'),
      controller: _invite,
      textInputAction: TextInputAction.done,
      autocorrect: false,
      enableSuggestions: false,
      onSubmitted: (_) => _submit(),
      style: TextStyle(fontSize: 15.5, color: p.strong),
      decoration: quietAuthFieldDecoration(context, hint: 'XXXX-XXXX', boxed: !phone),
    );

    final fields = QuietAuthFields(
      fields: [
        if (registering) ('Name', name),
        ('Email', email),
        ('Password', password),
        if (registering) (_inviteLabel, invite),
      ],
    );

    final submit = KeyedSubtree(
      key: const Key('login-submit'),
      child: QuietAuthButton(
        label: _busy ? (registering ? 'Creating…' : 'Signing in…') : (registering ? 'Create account' : 'Sign in'),
        onPressed: _busy ? null : _submit,
      ),
    );
    final toggle = QuietAuthLink(
      key: const Key('login-toggle'),
      label: registering ? 'Already have an account? Sign in' : 'Create an account',
      onPressed: _busy ? null : _toggleRegistering,
    );
    final forgot = QuietAuthLink(
      key: const Key('login-forgot'),
      label: 'Forgot password?',
      onPressed: _busy ? null : _openForgotPassword,
    );
    final remember = Row(
      children: [
        SizedBox(
          width: 18,
          height: 18,
          child: Checkbox(
            key: const Key('login-remember'),
            value: _remember,
            onChanged: _busy ? null : (v) => _set(() => _remember = v ?? true),
            activeColor: d.accent,
            materialTapTargetSize: MaterialTapTargetSize.shrinkWrap,
            visualDensity: VisualDensity.compact,
            shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(4)),
            side: BorderSide(color: d.hairlineStrong, width: 1.5),
          ),
        ),
        const SizedBox(width: 9),
        Expanded(
          child: GestureDetector(
            onTap: _busy ? null : () => _set(() => _remember = !_remember),
            child: Text('Keep me signed in', style: TextStyle(fontSize: 14, color: p.strong)),
          ),
        ),
        forgot,
      ],
    );

    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (phone) ...[const Center(child: QuietAuthBrandMark(size: 72)), SizedBox(height: registering ? 14 : 20)],
        QuietAuthHeading(title: title, subtitle: subtitle, center: phone),
        if (widget.notice != null) ...[
          const SizedBox(height: 16),
          QuietAuthNotice(key: const Key('login-notice'), message: widget.notice!),
        ],
        if (_resetNotice != null) ...[
          const SizedBox(height: 16),
          QuietAuthNotice(key: const Key('login-reset-notice'), message: _resetNotice!, positive: true),
        ],
        if (_approvalNotice != null) ...[
          const SizedBox(height: 16),
          QuietAuthNotice(key: const Key('login-approval-notice'), message: _approvalNotice!, positive: true),
        ],
        SizedBox(height: phone ? 20 : 18),
        server,
        if (_serverOpen && widget.serverSection != null)
          Padding(padding: const EdgeInsets.only(top: 10), child: widget.serverSection!),
        SizedBox(height: phone ? (registering ? 16 : 28) : 18),
        fields,
        if (registering) ...[
          SizedBox(height: phone ? 8 : 10),
          Padding(
            padding: EdgeInsets.only(left: phone ? 4 : 0),
            child: Text(
              "Use a password you don't use anywhere else.",
              style: TextStyle(fontSize: phone ? 12.5 : 13, color: p.muted),
            ),
          ),
          if (_registrationMode?.needsApproval ?? false)
            Padding(
              padding: EdgeInsets.only(left: phone ? 4 : 0, top: 4),
              child: Text(
                _approvalHint,
                key: const Key('login-approval-hint'),
                style: TextStyle(fontSize: phone ? 12.5 : 13, color: p.muted),
              ),
            ),
        ] else if (!phone) ...[
          const SizedBox(height: 14),
          remember,
        ],
        if (_error != null) ...[
          const SizedBox(height: 14),
          QuietAuthError(key: const Key('login-error'), message: _error!),
        ],
        SizedBox(height: phone ? (registering ? 20 : 28) : (registering ? 20 : 16)),
        submit,
        SizedBox(height: phone ? 22 : 12),
        if (phone) ...[
          if (!registering) ...[Center(child: forgot), const SizedBox(height: 18)],
          Center(child: toggle),
        ] else if (registering)
          Center(child: toggle)
        else
          Align(alignment: Alignment.centerLeft, child: toggle),
      ],
    );
  }
}
