part of 'server_section.dart';

// The quiet look of "PAI server" (boards SettingsServer and PhoneSettingsServer, PAI-FE-011). The address in a
// grouped card with "Now using" under it; Test connection and Save; what saving does as a warning; on desktop the
// two checks ("Before you save") as rows. Testing, saving, the confirmation dialogs and reset are the HUD section's.

extension _QuietServerSection on _ServerSectionState {
  Widget _quietBuild(BuildContext context) {
    final p = context.pai;
    final phone = paiIsPhone(context);
    final parsed = _parsed;
    final warning = parsed.ok ? parsed.address!.warning : null;
    final inputError = _inputError;
    final test = _test;

    final field = PaiTextBox(
      key: const Key('server-field'),
      controller: _ctrl,
      large: !phone,
      bare: phone,
      hint: 'http://192.168.1.20:8000',
      error: inputError != null,
      keyboardType: TextInputType.url,
      semanticLabel: 'PAI server',
      onChanged: (_) => _set(() => _test = null),
      onSubmitted: (_) => _runTest(),
    );

    Widget statusLine() {
      final (String text, Color color)? line = inputError != null
          ? (inputError, p.red)
          : test == null
          ? null
          : (test.message, test.ok ? p.green : p.red);
      if (line == null) return const SizedBox.shrink();
      return Padding(
        padding: const EdgeInsets.only(top: 8),
        child: Row(
          key: const Key('server-test-result'),
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Padding(
              padding: const EdgeInsets.only(top: 5),
              child: Container(
                width: 7,
                height: 7,
                decoration: BoxDecoration(color: line.$2, shape: BoxShape.circle),
              ),
            ),
            const SizedBox(width: 6),
            Expanded(
              child: Text(line.$1, style: TextStyle(fontSize: 12.5, color: line.$2)),
            ),
          ],
        ),
      );
    }

    final card = PaiGroup(
      dividerIndent: 14,
      children: [
        Padding(
          padding: EdgeInsets.fromLTRB(14, phone ? 10 : 12, 14, phone ? 10 : 12),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text(
                'Address',
                style: phone
                    ? TextStyle(fontSize: 13, color: p.muted)
                    : TextStyle(fontSize: 13.5, fontWeight: FontWeight.w500, color: p.strong),
              ),
              SizedBox(height: phone ? 4 : 8),
              field,
              if (!phone) statusLine(),
            ],
          ),
        ),
        PaiRow(
          title: 'Now using',
          trailing: Text(
            phone ? widget.currentUrl.replaceFirst(RegExp(r'^https?://'), '') : widget.currentUrl,
            key: const Key('server-now-using'),
            style: TextStyle(fontSize: phone ? 16 : 13, color: p.muted),
          ),
        ),
      ],
    );

    final busy = _testing || _saving;
    final testButton = PaiFormButton(
      _testing ? 'Testing…' : 'Test connection',
      key: const Key('server-test'),
      expand: phone,
      onPressed: busy ? null : _runTest,
    );
    final saveButton = PaiFormButton(
      _saving ? 'Saving…' : 'Save',
      key: const Key('server-save'),
      primary: true,
      expand: phone,
      onPressed: _changed && !busy ? _save : null,
    );
    final reset = widget.usingCustom
        ? PaiFormButton(
            'Reset to default',
            key: const Key('server-reset'),
            link: true,
            onPressed: _saving ? null : _reset,
          )
        : null;

    final target = parsed.ok ? parsed.address! : null;
    final switchNote = widget.signedIn && _changed && target != null
        ? PaiNote(
            'An account belongs to one server, so the sign-in from ${_hostOf(widget.currentUrl)} does not work on '
            '${target.host}. Sign in again afterwards.',
            key: const Key('server-switch-note'),
            lead: 'Saving switches server and signs you out.',
            tone: PaiNoteTone.warn,
          )
        : null;

    if (phone) {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          card,
          const PaiFootnote(
            'Use the computer’s IP (like 192.168.1.20) or a host name; the port defaults to '
            '${ServerAddress.defaultPort}.',
          ),
          if (inputError != null) ...[
            const SizedBox(height: 14),
            PaiNote(inputError, key: const Key('server-input-error'), tone: PaiNoteTone.bad),
          ],
          if (warning != null) ...[
            const SizedBox(height: 14),
            PaiNote(warning, key: const Key('server-http-warning'), tone: PaiNoteTone.warn),
          ],
          if (test != null) ...[
            const SizedBox(height: 14),
            test.ok
                ? Text(
                    test.message,
                    key: const Key('server-test-result'),
                    style: TextStyle(fontSize: 13, color: p.green),
                  )
                : PaiNote(test.message, key: const Key('server-test-result'), tone: PaiNoteTone.bad),
          ],
          const SizedBox(height: 18),
          Row(
            children: [
              Expanded(child: testButton),
              const SizedBox(width: 10),
              Expanded(child: saveButton),
            ],
          ),
          if (reset != null) ...[const SizedBox(height: 14), Center(child: reset)],
          const SizedBox(height: 18),
          const PaiFootnote('Switching server signs you out: an account belongs to one server.'),
        ],
      );
    }

    final String addressCheck;
    final Color? addressColor;
    if (_ctrl.text.trim().isEmpty) {
      (addressCheck, addressColor) = ('Not set', null);
    } else if (target == null) {
      (addressCheck, addressColor) = ('Not valid', p.red);
    } else {
      (addressCheck, addressColor) = ('Valid, ${target.scheme}', null);
    }
    final tested = test != null && target != null && _testedUrl == target.url;
    final (String testCheck, Color? testColor) = !tested
        ? ('Not run', null)
        : test.ok
        ? ('Passed', p.green)
        : ('Failed', p.red);

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        card,
        const SizedBox(height: 22),
        Row(children: [?reset, const Spacer(), testButton, const SizedBox(width: 8), saveButton]),
        if (switchNote != null) ...[const SizedBox(height: 22), switchNote],
        const SizedBox(height: 22),
        const PaiGroupLabel('Before you save'),
        PaiGroup(
          dividerIndent: 14,
          children: [
            PaiRow(
              title: 'Address',
              subtitle: 'A path, a query or spaces are refused',
              trailing: Text(
                addressCheck,
                key: const Key('server-check-address'),
                style: TextStyle(fontSize: 13, color: addressColor ?? p.muted),
              ),
            ),
            PaiRow(
              title: 'Connection test',
              subtitle: 'Nothing is saved until the test passes, or you choose to save anyway',
              trailing: Text(
                testCheck,
                key: const Key('server-check-test'),
                style: TextStyle(fontSize: 13, color: testColor ?? p.muted),
              ),
            ),
          ],
        ),
        PaiFootnote(
          warning ??
              'Plain http to a server outside your home network is allowed but warned about: anything you send, '
                  'including your password, can be read on the way.',
          key: warning == null ? null : const Key('server-http-warning'),
        ),
      ],
    );
  }
}

/// The host part of a URL ("192.168.1.20" from "http://192.168.1.20:8000"), for the warning sentence.
String _hostOf(String url) {
  final r = ServerAddress.parse(url);
  return r.ok ? r.address!.host : url;
}
