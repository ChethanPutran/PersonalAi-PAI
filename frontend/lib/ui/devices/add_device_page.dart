import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:qr_flutter/qr_flutter.dart';

import '../theme/theme.dart';
import '../widgets/pai/pai.dart';

/// "Add a device" (quiet look, PAI-FE-011): how to bring another device onto this account. Opened from the
/// Welcome page's two steps and from Devices ("Add device", "Add another device").
///
/// A device joins by running PAI and signing in with the same account, so this page only says how, and hands over
/// the one thing to type: the server address (with Copy, and as a QR code another phone's server picker can scan).
/// A computer runs the device agent (`pai-device`), configured through its environment variables. Nothing here
/// talks to the server and no password is shown or stored.
class AddDevicePage extends StatelessWidget {
  const AddDevicePage({super.key, required this.serverUrl, this.email, this.onBack});

  /// The address this app talks to: what the new device has to reach.
  final String serverUrl;

  /// The account's e-mail, filled into the computer's commands (null = a placeholder).
  final String? email;

  /// Null = pop this page.
  final VoidCallback? onBack;

  /// The commands that start the device agent on a Linux computer, pointed at [serverUrl].
  static String linuxCommands(String serverUrl, String? email) => [
    'pip install ./device        # from the PAI source folder',
    'export PAI_BACKEND_URL=$serverUrl',
    'export PAI_SERVER_EMAIL=${email ?? 'you@example.com'}',
    "export PAI_SERVER_PASSWORD='your password'",
    'pai-server',
  ].join('\n');

  static Future<void> open(BuildContext context, {required String serverUrl, String? email}) =>
      Navigator.of(context).push<void>(
        MaterialPageRoute<void>(
          builder: (_) => AddDevicePage(serverUrl: serverUrl, email: email),
        ),
      );

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    final commands = linuxCommands(serverUrl, email);

    Widget section(String label, List<Widget> children) => Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [PaiGroupLabel(label), const SizedBox(height: 8), ...children],
    );

    final qr = Container(
      key: const Key('add-device-qr'),
      padding: const EdgeInsets.all(10),
      decoration: BoxDecoration(
        // Always dark on white: scanners read inverted codes badly, so the code ignores the dark theme.
        color: Colors.white,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: d.hairline),
      ),
      child: QrImageView(
        data: serverUrl,
        size: phone ? 132 : 148,
        padding: EdgeInsets.zero,
        backgroundColor: Colors.white,
        semanticsLabel: 'QR code of the server address $serverUrl',
      ),
    );

    final address = PaiGroup(
      dividerIndent: 14,
      children: [
        PaiRow(
          key: const Key('add-device-address'),
          title: serverUrl,
          subtitle: 'Server address',
          trailing: _CopyButton(key: const Key('add-device-copy-address'), text: serverUrl, what: 'Address'),
        ),
      ],
    );

    final phoneSteps = Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              _Step(n: 1, text: 'Install the PAI app on the phone or tablet.'),
              _Step(n: 2, text: 'Open it and tap Change on the sign-in page.'),
              _Step(n: 3, text: 'Scan this code, or type the address below. Then sign in with this account.'),
            ],
          ),
        ),
        const SizedBox(width: 16),
        qr,
      ],
    );

    final code = Container(
      key: const Key('add-device-commands'),
      padding: const EdgeInsets.fromLTRB(14, 12, 8, 12),
      decoration: BoxDecoration(
        color: d.field,
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: d.hairline),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Expanded(
            child: SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              child: SelectableText(
                commands,
                style: PaiText.mono(size: 12.5, color: p.strong).copyWith(height: 1.55),
              ),
            ),
          ),
          _CopyButton(key: const Key('add-device-copy-commands'), text: commands, what: 'Commands'),
        ],
      ),
    );

    final body = Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        const PaiLargeTitle(
          'Add a device',
          subtitle: 'Every device runs PAI and signs in with your account. It then shows up in Devices.',
        ),
        const SizedBox(height: 20),
        section('Phone or tablet', [phoneSteps, const SizedBox(height: 12), address]),
        const SizedBox(height: 24),
        section('Computer (Linux)', [
          Text(
            'Install the device agent and start it with these settings:',
            style: TextStyle(fontSize: 14, height: 1.45, color: p.muted),
          ),
          const SizedBox(height: 8),
          code,
          const SizedBox(height: 8),
          const PaiFootnote(
            'The agent signs in with your password; put it in the environment, never in a file you share. '
            'device/README.md lists every setting.',
          ),
        ]),
        const SizedBox(height: 24),
        const PaiNote(
          'A new device cannot be used from your other devices until you allow it. Turn on remote use for it in '
          'Devices once it shows up.',
          lead: 'Remote use is off at first.',
        ),
      ],
    );

    return Scaffold(
      backgroundColor: phone ? d.grouped : d.base,
      body: SafeArea(
        child: ListView(
          key: const Key('add-device-page'),
          padding: EdgeInsets.fromLTRB(20, 8, 20, 32),
          children: [
            Align(
              alignment: Alignment.centerLeft,
              child: TextButton.icon(
                key: const Key('add-device-back'),
                onPressed: onBack ?? () => Navigator.of(context).maybePop(),
                icon: PaiIcon(PaiGlyphs.chevronLeft, size: 16, color: d.accentText),
                label: Text('Back', style: TextStyle(fontSize: 15, color: d.accentText)),
              ),
            ),
            const SizedBox(height: 4),
            Center(
              child: ConstrainedBox(constraints: const BoxConstraints(maxWidth: 640), child: body),
            ),
          ],
        ),
      ),
    );
  }
}

class _Step extends StatelessWidget {
  const _Step({required this.n, required this.text});
  final int n;
  final String text;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return Padding(
      padding: const EdgeInsets.only(bottom: 10),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Container(
            width: 22,
            height: 22,
            alignment: Alignment.center,
            decoration: BoxDecoration(shape: BoxShape.circle, color: d.field),
            child: Text(
              '$n',
              style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: p.strong),
            ),
          ),
          const SizedBox(width: 10),
          Expanded(
            child: Text(text, style: TextStyle(fontSize: 14.5, height: 1.4, color: p.strong)),
          ),
        ],
      ),
    );
  }
}

/// Copies [text]; says so for a moment.
class _CopyButton extends StatefulWidget {
  const _CopyButton({super.key, required this.text, required this.what});
  final String text;
  final String what;

  @override
  State<_CopyButton> createState() => _CopyButtonState();
}

class _CopyButtonState extends State<_CopyButton> {
  bool _copied = false;

  Future<void> _copy() async {
    await Clipboard.setData(ClipboardData(text: widget.text));
    if (!mounted) return;
    setState(() => _copied = true);
    await Future<void>.delayed(const Duration(seconds: 2));
    if (mounted) setState(() => _copied = false);
  }

  @override
  Widget build(BuildContext context) => PaiPillButton(
    label: _copied ? 'Copied' : 'Copy',
    glyph: _copied ? PaiGlyphs.check : PaiGlyphs.copy,
    filled: false,
    onPressed: _copy,
  );
}
