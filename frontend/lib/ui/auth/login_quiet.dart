part of 'login_screen.dart';

// The quiet look's sign-in (boards SignIn and PhoneSignIn, PAI-FE-011): on desktop what PAI is on the left and the
// form on the right; on a phone the mark, the server row, email and password in one card, and Sign in. Signing in,
// registering and the server editor are the HUD screen's; nothing here stores what is typed.

extension _QuietLogin on _LoginScreenState {
  String get _serverHost {
    final u = Uri.tryParse(widget.auth.baseUrl);
    if (u == null || u.host.isEmpty) return widget.auth.baseUrl;
    return u.hasPort && u.port != 80 && u.port != 443 ? '${u.host}:${u.port}' : u.host;
  }

  Widget _quietBuild(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    if (phone) {
      return Scaffold(
        backgroundColor: d.grouped,
        resizeToAvoidBottomInset: true,
        body: SafeArea(
          child: Column(
            children: [
              Expanded(
                child: SingleChildScrollView(
                  padding: const EdgeInsets.fromLTRB(24, 60, 24, 24),
                  child: _quietForm(context, phone: true),
                ),
              ),
              Padding(
                padding: const EdgeInsets.fromLTRB(24, 0, 24, 14),
                child: Text(
                  'Your sign-in stays on this phone and your PAI server.',
                  textAlign: TextAlign.center,
                  style: TextStyle(fontSize: 12.5, color: context.pai.muted),
                ),
              ),
            ],
          ),
        ),
      );
    }
    return Scaffold(
      backgroundColor: d.base,
      resizeToAvoidBottomInset: true,
      body: Row(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Expanded(
            flex: 9,
            child: Container(
              decoration: BoxDecoration(
                color: d.grouped,
                border: Border(right: BorderSide(color: d.hairline)),
              ),
              padding: const EdgeInsets.fromLTRB(64, 56, 64, 52),
              child: _pitch(context),
            ),
          ),
          Expanded(
            flex: 11,
            child: Center(
              child: SingleChildScrollView(
                padding: const EdgeInsets.symmetric(horizontal: 40, vertical: 32),
                child: ConstrainedBox(
                  constraints: const BoxConstraints(maxWidth: 380),
                  child: _quietForm(context, phone: false),
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _brandMark(double size) => Container(
    width: size,
    height: size,
    alignment: Alignment.center,
    decoration: BoxDecoration(color: PaiTileColors.blue, borderRadius: BorderRadius.circular(size * 0.28)),
    child: PaiIcon(PaiGlyphs.brand, size: size * 0.55, color: Colors.white, strokeWidth: 2.2),
  );

  Widget _pitch(BuildContext context) {
    final p = context.pai;
    Widget point(PaiGlyph g, Color c, String title, String text) => Padding(
      padding: const EdgeInsets.only(bottom: 18),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          PaiTile(g, color: c, size: 32),
          const SizedBox(width: 14),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  title,
                  style: TextStyle(fontSize: 14.5, fontWeight: FontWeight.w600, color: p.strong),
                ),
                const SizedBox(height: 1),
                Text(text, style: TextStyle(fontSize: 13.5, height: 1.35, color: p.muted)),
              ],
            ),
          ),
        ],
      ),
    );
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Row(
          children: [
            _brandMark(34),
            const SizedBox(width: 10),
            Text(
              'PAI',
              style: TextStyle(fontSize: 19, fontWeight: FontWeight.w700, color: p.strong),
            ),
          ],
        ),
        const Spacer(),
        ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 420),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                'One assistant across all your devices',
                style: TextStyle(
                  fontSize: 36,
                  fontWeight: FontWeight.w700,
                  letterSpacing: -1.2,
                  height: 1.18,
                  color: p.strong,
                ),
              ),
              const SizedBox(height: 28),
              point(
                PaiGlyphs.laptop,
                PaiTileColors.blue,
                'Runs where it should',
                'Ask on your phone, let the desktop do the work.',
              ),
              point(
                PaiGlyphs.shield,
                PaiTileColors.amber,
                'Asks before risky steps',
                'You approve deletes, commands and anything that costs money.',
              ),
              point(
                PaiGlyphs.server,
                PaiTileColors.teal,
                'Keeps your data on your server',
                'Notes, files and history stay where you run PAI.',
              ),
            ],
          ),
        ),
        const Spacer(),
        Text('Need help? Ask your admin', style: TextStyle(fontSize: 12.5, color: p.muted)),
      ],
    );
  }

  InputDecoration _fieldDeco(BuildContext context, {String? hint, Widget? suffix, bool boxed = true}) {
    final d = context.design;
    final p = context.pai;
    OutlineInputBorder b(Color c, [double w = 1]) => OutlineInputBorder(
      borderRadius: BorderRadius.circular(10),
      borderSide: BorderSide(color: c, width: w),
    );
    return InputDecoration(
      isDense: true,
      hintText: hint,
      hintStyle: TextStyle(fontSize: 15, color: p.faint),
      filled: boxed,
      fillColor: d.raised,
      contentPadding: boxed ? const EdgeInsets.symmetric(horizontal: 13, vertical: 13) : EdgeInsets.zero,
      border: boxed ? b(d.hairlineStrong) : InputBorder.none,
      enabledBorder: boxed ? b(d.hairlineStrong) : InputBorder.none,
      focusedBorder: boxed ? b(d.accent, 1.5) : InputBorder.none,
      suffixIcon: suffix,
      suffixIconConstraints: const BoxConstraints(minWidth: 0, minHeight: 0),
    );
  }

  Widget _quietForm(BuildContext context, {required bool phone}) {
    final d = context.design;
    final p = context.pai;
    final title = _isRegistering ? 'Create your account' : 'Sign in to PAI';
    final subtitle = phone
        ? 'Your personal assistant, across all your devices.'
        : _isRegistering
        ? 'Make an account on your PAI server.'
        : 'Use the account your PAI server knows you by.';

    final server = Container(
      key: const Key('login-server'),
      padding: EdgeInsets.fromLTRB(14, phone ? 10 : 9, 8, phone ? 10 : 9),
      decoration: BoxDecoration(
        color: phone ? d.raised : d.grouped,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: d.hairline),
      ),
      child: Row(
        children: [
          phone
              ? PaiTile(PaiGlyphs.server, color: PaiTileColors.grey, size: 28)
              : PaiIcon(PaiGlyphs.server, size: 16, color: p.muted),
          SizedBox(width: phone ? 12 : 10),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  'Server',
                  style: TextStyle(fontSize: phone ? 13 : 11.5, color: p.muted),
                ),
                Text(
                  _serverHost,
                  key: const Key('login-server-host'),
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(fontSize: phone ? 15 : 14, fontWeight: FontWeight.w600, color: p.strong),
                ),
              ],
            ),
          ),
          if (widget.serverSection != null)
            TextButton(
              key: const Key('login-server-change'),
              onPressed: () => _set(() => _serverOpen = !_serverOpen),
              child: Text(
                _serverOpen ? 'Done' : 'Change',
                style: TextStyle(fontSize: phone ? 15 : 13, fontWeight: FontWeight.w600, color: d.accentText),
              ),
            ),
        ],
      ),
    );

    final eye = IconButton(
      key: const Key('login-show-password'),
      tooltip: _showPassword ? 'Hide password' : 'Show password',
      onPressed: () => _set(() => _showPassword = !_showPassword),
      icon: phone
          ? PaiIcon(PaiGlyphs.eye, size: 20, color: p.muted)
          : Text(
              _showPassword ? 'Hide' : 'Show',
              style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: p.muted),
            ),
    );
    final email = TextField(
      key: const Key('login-email'),
      controller: _email,
      keyboardType: TextInputType.emailAddress,
      textInputAction: TextInputAction.next,
      autofillHints: const [AutofillHints.email],
      style: TextStyle(fontSize: 15.5, color: p.strong),
      decoration: _fieldDeco(context, hint: 'you@example.com', boxed: !phone),
    );
    final password = TextField(
      key: const Key('login-password'),
      controller: _password,
      obscureText: !_showPassword,
      textInputAction: TextInputAction.done,
      autofillHints: const [AutofillHints.password],
      onSubmitted: (_) => _submit(),
      style: TextStyle(fontSize: 15.5, color: p.strong),
      decoration: _fieldDeco(context, suffix: eye, boxed: !phone),
    );

    Widget label(String text) => Padding(
      padding: const EdgeInsets.only(bottom: 6),
      child: Text(
        text,
        style: TextStyle(
          fontSize: phone ? 12.5 : 13,
          fontWeight: phone ? FontWeight.w500 : FontWeight.w600,
          color: phone ? p.muted : p.strong,
        ),
      ),
    );

    final fields = phone
        ? Container(
            decoration: BoxDecoration(
              color: d.raised,
              borderRadius: BorderRadius.circular(14),
              border: Border.all(color: d.hairline),
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Padding(
                  padding: const EdgeInsets.fromLTRB(14, 10, 14, 10),
                  child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [label('Email'), email]),
                ),
                Divider(height: 1, thickness: 1, color: d.hairline, indent: 14),
                Padding(
                  padding: const EdgeInsets.fromLTRB(14, 10, 4, 6),
                  child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [label('Password'), password]),
                ),
              ],
            ),
          )
        : Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [label('Email'), email, const SizedBox(height: 16), label('Password'), password],
          );

    final error = _error == null
        ? null
        : Semantics(
            liveRegion: true,
            child: Container(
              key: const Key('login-error'),
              padding: const EdgeInsets.all(12),
              decoration: BoxDecoration(color: p.red.withValues(alpha: 0.10), borderRadius: BorderRadius.circular(10)),
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  PaiIcon(PaiGlyphs.error, size: 16, color: p.red),
                  const SizedBox(width: 8),
                  Expanded(
                    child: Text(_error!, style: TextStyle(fontSize: 13, height: 1.4, color: p.strong)),
                  ),
                ],
              ),
            ),
          );

    final submit = PaiPillButton(
      key: const Key('login-submit'),
      label: _busy ? (_isRegistering ? 'Creating…' : 'Signing in…') : (_isRegistering ? 'Create account' : 'Sign in'),
      height: phone ? 52 : 42,
      radius: phone ? 14 : 10,
      expand: true,
      onPressed: _busy ? null : _submit,
    );
    final toggle = TextButton(
      key: const Key('login-toggle'),
      onPressed: _busy
          ? null
          : () => _set(() {
              _isRegistering = !_isRegistering;
              _error = null;
            }),
      style: TextButton.styleFrom(padding: phone ? null : EdgeInsets.zero, minimumSize: const Size(0, 32)),
      child: Text(
        _isRegistering ? 'I already have an account' : 'Create an account',
        style: TextStyle(fontSize: phone ? 15 : 13, fontWeight: FontWeight.w500, color: d.accentText),
      ),
    );

    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: phone ? CrossAxisAlignment.stretch : CrossAxisAlignment.stretch,
      children: [
        if (phone) ...[Center(child: _brandMark(72)), const SizedBox(height: 20)],
        Text(
          title,
          textAlign: phone ? TextAlign.center : TextAlign.start,
          style: TextStyle(
            fontSize: phone ? 26 : 26,
            fontWeight: FontWeight.w700,
            letterSpacing: -0.7,
            color: p.strong,
          ),
        ),
        const SizedBox(height: 6),
        Text(
          subtitle,
          textAlign: phone ? TextAlign.center : TextAlign.start,
          style: TextStyle(fontSize: phone ? 15 : 14, color: p.muted),
        ),
        if (widget.notice != null) ...[
          const SizedBox(height: 16),
          Container(
            key: const Key('login-notice'),
            padding: const EdgeInsets.all(12),
            decoration: BoxDecoration(color: p.amber.withValues(alpha: 0.12), borderRadius: BorderRadius.circular(10)),
            child: Text(widget.notice!, style: TextStyle(fontSize: 13, height: 1.4, color: p.strong)),
          ),
        ],
        SizedBox(height: phone ? 20 : 18),
        server,
        if (_serverOpen && widget.serverSection != null)
          Padding(padding: const EdgeInsets.only(top: 10), child: widget.serverSection!),
        SizedBox(height: phone ? 28 : 18),
        fields,
        if (error != null) ...[const SizedBox(height: 14), error],
        SizedBox(height: phone ? 28 : 24),
        submit,
        SizedBox(height: phone ? 22 : 12),
        if (phone) Center(child: toggle) else Align(alignment: Alignment.centerLeft, child: toggle),
      ],
    );
  }
}
