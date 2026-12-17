import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:qr_flutter/qr_flutter.dart';

import '../../auth/two_factor.dart';
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';

/// Where the section is in its flow.
enum TwoFactorStep { loading, off, password, scan, codes, on, renew, disable }

/// "Two-step verification" in Settings › Security (PAI-SEC-014): turn it on (password, then scan the QR code or type
/// the key in an authenticator app, then the first code), see the ten recovery codes once, make new ones, or turn it
/// off (password + a code). The secret is shown only during setup and never kept by the app.
class TwoFactorSection extends StatefulWidget {
  const TwoFactorSection({super.key, required this.service});

  final TwoFactorService service;

  @override
  State<TwoFactorSection> createState() => _TwoFactorSectionState();
}

class _TwoFactorSectionState extends State<TwoFactorSection> {
  final _password = TextEditingController();
  final _code = TextEditingController();
  TwoFactorStep _step = TwoFactorStep.loading;
  TwoFactorStatus _status = const TwoFactorStatus();
  TwoFactorSetup? _setup;
  List<String> _codes = const [];
  bool _busy = false;
  String? _error;

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void dispose() {
    _password.dispose();
    _code.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    try {
      final status = await widget.service.status();
      if (!mounted) return;
      setState(() {
        _status = status;
        _step = status.enabled ? TwoFactorStep.on : TwoFactorStep.off;
        _error = null;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _step = TwoFactorStep.off;
        _error = twoFactorMessage(e);
      });
    }
  }

  void _go(TwoFactorStep step) => setState(() {
    _step = step;
    _error = null;
    _password.clear();
    _code.clear();
  });

  Future<void> _run(Future<void> Function() action) async {
    if (_busy) return;
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await action();
    } catch (e) {
      if (mounted) setState(() => _error = twoFactorMessage(e));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _startSetup() => _run(() async {
    final setup = await widget.service.setup(_password.text);
    if (!mounted) return;
    setState(() {
      _setup = setup;
      _password.clear();
      _step = TwoFactorStep.scan;
    });
  });

  Future<void> _confirm() => _run(() async {
    final codes = await widget.service.confirm(_code.text);
    if (!mounted) return;
    setState(() {
      _codes = codes;
      _setup = null;
      _code.clear();
      _step = TwoFactorStep.codes;
    });
  });

  Future<void> _renew() => _run(() async {
    final codes = await widget.service.newRecoveryCodes(password: _password.text, code: _code.text);
    if (!mounted) return;
    setState(() {
      _codes = codes;
      _password.clear();
      _code.clear();
      _step = TwoFactorStep.codes;
    });
  });

  Future<void> _disable() => _run(() async {
    await widget.service.disable(password: _password.text, code: _code.text);
    if (!mounted) return;
    _password.clear();
    _code.clear();
    await _load();
  });

  @override
  Widget build(BuildContext context) {
    final phone = paiIsPhone(context);
    final children = switch (_step) {
      TwoFactorStep.loading => [const Center(child: CircularProgressIndicator(strokeWidth: 2))],
      TwoFactorStep.off => _offView(context),
      TwoFactorStep.password => _passwordStep(context),
      TwoFactorStep.scan => _scanStep(context, phone: phone),
      TwoFactorStep.codes => _codesView(context),
      TwoFactorStep.on => _onView(context),
      TwoFactorStep.renew => _confirmForm(
        context,
        intro: 'Make ten new recovery codes. The old ones stop working.',
        label: 'Make new codes',
        onSubmit: _renew,
      ),
      TwoFactorStep.disable => _confirmForm(
        context,
        intro: 'Turn off two-step verification. Signing in will ask only for your password.',
        label: 'Turn off',
        danger: true,
        onSubmit: _disable,
      ),
    };
    return Column(
      key: const Key('two-factor-section'),
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        ...children,
        if (_error != null) ...[
          const SizedBox(height: 16),
          PaiNote(
            _error!,
            key: const Key('two-factor-section-error'),
            lead: 'Nothing was changed',
            tone: PaiNoteTone.bad,
          ),
        ],
      ],
    );
  }

  Widget _statusGroup(BuildContext context) {
    final p = context.pai;
    final on = _status.enabled;
    final since = _status.enabledAt;
    final subtitle = on
        ? 'On${since == null ? '' : ' since ${since.year}-${_two(since.month)}-${_two(since.day)}'} · '
              '${_status.recoveryCodesLeft} recovery codes left'
        : 'After your password, signing in also asks for a code from your phone.';
    return PaiGroup(
      dividerIndent: 14,
      children: [
        PaiFieldRow(
          title: 'Code from an authenticator app',
          subtitle: subtitle,
          field: Text(
            on ? 'On' : 'Off',
            key: const Key('two-factor-state'),
            style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: on ? p.green : p.muted),
          ),
        ),
      ],
    );
  }

  static String _two(int n) => n.toString().padLeft(2, '0');

  List<Widget> _offView(BuildContext context) => [
    _statusGroup(context),
    const SizedBox(height: 14),
    if (_status.required) ...[
      const PaiNote(
        'This server requires two-step verification for administrators. Turn it on to use the admin panel.',
        lead: 'Required',
        tone: PaiNoteTone.warn,
      ),
      const SizedBox(height: 14),
    ],
    Align(
      alignment: Alignment.centerRight,
      child: PaiFormButton(
        'Turn on',
        key: const Key('two-factor-turn-on'),
        primary: true,
        expand: paiIsPhone(context),
        onPressed: () => _go(TwoFactorStep.password),
      ),
    ),
    const SizedBox(height: 18),
    const PaiFootnote(
      'You need an authenticator app (Google Authenticator, Microsoft Authenticator, 1Password, Aegis...). Devices '
      'that sign in with your password (a pai-device started with PAI_SERVER_PASSWORD) cannot type a code: add them '
      'from this app instead.',
    ),
  ];

  PaiTextBox _box(Key key, TextEditingController c, String label, {bool secret = false, bool code = false}) =>
      PaiTextBox(
        key: key,
        controller: c,
        obscure: secret,
        alignRight: true,
        bare: paiIsPhone(context),
        width: paiIsPhone(context) ? null : 200,
        mono: code,
        semanticLabel: label,
        maxLength: code ? 11 : 200,
        keyboardType: code ? TextInputType.visiblePassword : null,
        autofillHints: secret ? const [AutofillHints.password] : const [AutofillHints.oneTimeCode],
        onChanged: (_) => setState(() => _error = null),
      );

  Widget _actions(BuildContext context, String label, VoidCallback onSubmit, {bool danger = false}) {
    final phone = paiIsPhone(context);
    final go = PaiFormButton(
      label,
      key: const Key('two-factor-submit'),
      primary: !danger,
      danger: danger,
      expand: phone,
      busy: _busy,
      onPressed: _busy ? null : onSubmit,
    );
    final cancel = PaiFormButton(
      'Cancel',
      key: const Key('two-factor-cancel'),
      expand: phone,
      onPressed: _busy ? null : _load,
    );
    if (phone) return Column(children: [go, const SizedBox(height: 8), cancel]);
    return Row(mainAxisAlignment: MainAxisAlignment.end, children: [cancel, const SizedBox(width: 8), go]);
  }

  List<Widget> _passwordStep(BuildContext context) => [
    const PaiFootnote('Step 1 of 3: enter your password to start.'),
    const SizedBox(height: 10),
    PaiGroup(
      dividerIndent: 14,
      children: [
        PaiFieldRow(
          title: 'Password',
          field: _box(const Key('two-factor-password'), _password, 'Password', secret: true),
        ),
      ],
    ),
    const SizedBox(height: 18),
    _actions(context, 'Continue', _startSetup),
  ];

  List<Widget> _scanStep(BuildContext context, {required bool phone}) {
    final p = context.pai;
    final d = context.design;
    final setup = _setup!;
    final qr = Container(
      padding: const EdgeInsets.all(10),
      decoration: BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: d.hairline),
      ),
      child: QrImageView(
        key: const Key('two-factor-qr'),
        data: setup.otpauthUri,
        size: phone ? 160 : 168,
        padding: EdgeInsets.zero,
        backgroundColor: Colors.white,
        semanticsLabel: 'QR code to add PAI to an authenticator app',
      ),
    );
    final key = Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text('Or type this key', style: TextStyle(fontSize: 12.5, color: p.muted)),
        const SizedBox(height: 6),
        SelectableText(
          setup.secret,
          key: const Key('two-factor-key'),
          style: TextStyle(fontSize: 15, fontFamily: PaiFonts.mono, letterSpacing: 1.2, color: p.strong),
        ),
        const SizedBox(height: 4),
        Text(
          'Account ${setup.account} · time-based · 6 digits',
          style: TextStyle(fontSize: 12, color: p.muted),
        ),
        const SizedBox(height: 8),
        PaiFormButton(
          'Copy key',
          key: const Key('two-factor-copy-key'),
          link: true,
          onPressed: () => Clipboard.setData(ClipboardData(text: setup.secret.replaceAll(' ', ''))),
        ),
      ],
    );
    return [
      const PaiFootnote('Step 2 of 3: scan this with your authenticator app, then type the 6-digit code it shows.'),
      const SizedBox(height: 12),
      if (phone) ...[Center(child: qr), const SizedBox(height: 14), key] else
        Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            qr,
            const SizedBox(width: 20),
            Expanded(child: key),
          ],
        ),
      const SizedBox(height: 16),
      PaiGroup(
        dividerIndent: 14,
        children: [
          PaiFieldRow(
            title: '6-digit code',
            field: _box(const Key('two-factor-code'), _code, '6-digit code', code: true),
          ),
        ],
      ),
      const SizedBox(height: 18),
      _actions(context, 'Turn on', _confirm),
    ];
  }

  List<Widget> _codesView(BuildContext context) {
    final p = context.pai;
    final d = context.design;
    return [
      const PaiNote(
        'Each one signs you in once if your phone is not at hand. Keep them somewhere safe, away from this device. '
        'They are not shown again.',
        lead: 'Save your recovery codes',
        tone: PaiNoteTone.warn,
      ),
      const SizedBox(height: 14),
      Container(
        key: const Key('two-factor-recovery-codes'),
        padding: const EdgeInsets.all(14),
        decoration: BoxDecoration(
          color: d.raised,
          borderRadius: BorderRadius.circular(10),
          border: Border.all(color: d.hairline),
        ),
        child: Wrap(
          spacing: 24,
          runSpacing: 8,
          children: [
            for (final c in _codes)
              SizedBox(
                width: 110,
                child: Text(c, style: TextStyle(fontFamily: PaiFonts.mono, fontSize: 14, color: p.strong)),
              ),
          ],
        ),
      ),
      const SizedBox(height: 16),
      Row(
        mainAxisAlignment: MainAxisAlignment.end,
        children: [
          PaiFormButton(
            'Copy',
            key: const Key('two-factor-copy-codes'),
            onPressed: () => Clipboard.setData(ClipboardData(text: _codes.join('\n'))),
          ),
          const SizedBox(width: 8),
          PaiFormButton(
            'I saved them',
            key: const Key('two-factor-codes-done'),
            primary: true,
            onPressed: () {
              setState(() => _codes = const []);
              _load();
            },
          ),
        ],
      ),
    ];
  }

  List<Widget> _onView(BuildContext context) {
    final phone = paiIsPhone(context);
    final renew = PaiFormButton(
      'New recovery codes',
      key: const Key('two-factor-renew'),
      expand: phone,
      onPressed: () => _go(TwoFactorStep.renew),
    );
    final off = PaiFormButton(
      'Turn off',
      key: const Key('two-factor-turn-off'),
      danger: true,
      expand: phone,
      onPressed: _status.required ? null : () => _go(TwoFactorStep.disable),
    );
    return [
      _statusGroup(context),
      const SizedBox(height: 18),
      if (phone)
        Column(children: [renew, const SizedBox(height: 8), off])
      else
        Row(mainAxisAlignment: MainAxisAlignment.end, children: [renew, const SizedBox(width: 8), off]),
      const SizedBox(height: 18),
      PaiFootnote(
        _status.required
            ? 'This server requires two-step verification for administrators, so it cannot be turned off.'
            : 'Lost your phone and your recovery codes? Your server admin can turn it off for your account.',
      ),
    ];
  }

  List<Widget> _confirmForm(
    BuildContext context, {
    required String intro,
    required String label,
    required Future<void> Function() onSubmit,
    bool danger = false,
  }) => [
    PaiFootnote(intro),
    const SizedBox(height: 10),
    PaiGroup(
      dividerIndent: 14,
      children: [
        PaiFieldRow(
          title: 'Password',
          field: _box(const Key('two-factor-password'), _password, 'Password', secret: true),
        ),
        PaiFieldRow(
          title: 'Code',
          subtitle: paiIsPhone(context) ? null : 'From your app, or a recovery code',
          field: _box(const Key('two-factor-code'), _code, 'Code', code: true),
        ),
      ],
    ),
    const SizedBox(height: 18),
    _actions(context, label, onSubmit, danger: danger),
  ];
}
