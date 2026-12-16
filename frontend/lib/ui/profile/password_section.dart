import 'package:flutter/material.dart';

import '../../profile/account_service.dart';
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';

/// The server's limits on a new password (`PasswordChange` in `api/routes/account.py`).
const int kPasswordMinLength = 8;
const int kPasswordMaxLength = 72;

/// "Password" in Settings (boards SettingsPassword and PhoneSettingsPassword): the current password, a new one
/// twice, Update. The server signs every other session out and hands this device a new token, so it stays signed
/// in. Checks that need no server (length, the two new ones match, different from the current one) run as you type.
class PasswordSection extends StatefulWidget {
  const PasswordSection({super.key, required this.service});
  final AccountService service;

  @override
  State<PasswordSection> createState() => _PasswordSectionState();
}

class _PasswordSectionState extends State<PasswordSection> {
  final _current = TextEditingController();
  final _next = TextEditingController();
  final _repeat = TextEditingController();
  bool _saving = false;
  String? _error;
  bool _done = false;

  @override
  void dispose() {
    _current.dispose();
    _next.dispose();
    _repeat.dispose();
    super.dispose();
  }

  String? get _nextProblem {
    final n = _next.text;
    if (n.isEmpty) return null;
    if (n.length < kPasswordMinLength) return 'At least $kPasswordMinLength characters';
    if (n.length > kPasswordMaxLength) return 'At most $kPasswordMaxLength characters';
    if (n == _current.text) return 'Choose one different from the current password';
    return null;
  }

  String? get _repeatProblem =>
      _repeat.text.isNotEmpty && _repeat.text != _next.text ? 'Does not match the new password' : null;

  bool get _ready =>
      _current.text.isNotEmpty &&
      _next.text.isNotEmpty &&
      _repeat.text.isNotEmpty &&
      _nextProblem == null &&
      _repeatProblem == null;

  void _changed(String _) => setState(() {
    _error = null;
    _done = false;
  });

  void _clear() => setState(() {
    _current.clear();
    _next.clear();
    _repeat.clear();
    _error = null;
    _done = false;
  });

  Future<void> _submit() async {
    if (!_ready || _saving) return;
    setState(() {
      _saving = true;
      _error = null;
      _done = false;
    });
    try {
      await widget.service.changePassword(current: _current.text, next: _next.text);
      if (!mounted) return;
      setState(() {
        _saving = false;
        _done = true;
        _current.clear();
        _next.clear();
        _repeat.clear();
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _saving = false;
        _error = accountErrorMessage(e);
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    final phone = paiIsPhone(context);
    final width = phone ? null : 240.0;
    PaiTextBox box(
      Key key,
      TextEditingController c,
      String label, {
      bool error = false,
      List<String>? hints,
      String? hint,
    }) => PaiTextBox(
      key: key,
      controller: c,
      obscure: true,
      alignRight: true,
      bare: phone,
      hint: phone ? hint : null,
      width: width,
      error: error,
      semanticLabel: label,
      maxLength: kPasswordMaxLength + 1,
      autofillHints: hints,
      onChanged: _changed,
      onSubmitted: (_) => _submit(),
    );
    final nextProblem = _nextProblem;
    final repeatProblem = _repeatProblem;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (!phone) const PaiGroupLabel('Change password'),
        AutofillGroup(
          child: PaiGroup(
            dividerIndent: 14,
            children: [
              PaiFieldRow(
                title: phone ? 'Current' : 'Current password',
                field: box(
                  const Key('password-current'),
                  _current,
                  'Current password',
                  hints: const [AutofillHints.password],
                ),
              ),
              PaiFieldRow(
                title: phone ? 'New' : 'New password',
                subtitle: phone ? null : nextProblem ?? '$kPasswordMinLength to $kPasswordMaxLength characters',
                subtitleIsError: nextProblem != null,
                field: box(
                  const Key('password-new'),
                  _next,
                  'New password',
                  error: nextProblem != null,
                  hints: const [AutofillHints.newPassword],
                  hint: 'At least $kPasswordMinLength characters',
                ),
              ),
              PaiFieldRow(
                title: phone ? 'Repeat new' : 'Repeat new password',
                subtitle: phone ? null : repeatProblem,
                subtitleIsError: true,
                field: box(
                  const Key('password-repeat'),
                  _repeat,
                  'Repeat new password',
                  error: repeatProblem != null,
                  hints: const [AutofillHints.newPassword],
                  hint: 'Type it again',
                ),
              ),
            ],
          ),
        ),
        if (phone)
          PaiFootnote(
            nextProblem ??
                repeatProblem ??
                '$kPasswordMinLength to $kPasswordMaxLength characters, different from the current one.',
          )
        else
          const PaiFootnote(
            'An account belongs to this PAI server. There is no reset by e-mail; if you forget it, your server admin '
            'can help.',
          ),
        if (_error != null) ...[
          const SizedBox(height: 18),
          PaiNote(
            'Nothing was changed. Try again.',
            key: const Key('password-error'),
            lead: _error!.endsWith('.') ? _error! : '${_error!}.',
            tone: PaiNoteTone.bad,
          ),
        ],
        if (_done) ...[
          const SizedBox(height: 18),
          Text(
            'Password changed. Your other sessions are signed out.',
            key: const Key('password-done'),
            style: TextStyle(fontSize: 12.5, color: p.green),
          ),
        ],
        SizedBox(height: phone ? 18 : 22),
        if (phone)
          PaiFormButton(
            'Update password',
            key: const Key('password-submit'),
            primary: true,
            expand: true,
            busy: _saving,
            onPressed: _ready ? _submit : null,
          )
        else
          Row(
            mainAxisAlignment: MainAxisAlignment.end,
            children: [
              PaiFormButton('Cancel', key: const Key('password-cancel'), onPressed: _saving ? null : _clear),
              const SizedBox(width: 8),
              PaiFormButton(
                'Update password',
                key: const Key('password-submit'),
                primary: true,
                busy: _saving,
                onPressed: _ready ? _submit : null,
              ),
            ],
          ),
        SizedBox(height: phone ? 18 : 22),
        if (phone)
          const PaiFootnote(
            'This phone stays signed in. The web pages and your other devices sign out and ask for the new password. '
            'There is no reset by e-mail; your server admin can help if you forget it.',
          )
        else
          const PaiNote(
            'the web pages, your other devices and any open terminal sign out and need the new password. Devices '
            'that run the PAI agent keep their own device sign-in.',
            lead: 'After the change',
          ),
      ],
    );
  }
}
