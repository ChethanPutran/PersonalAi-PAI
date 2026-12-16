import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;

import '../../config/server_address.dart';
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';
import 'auth_quiet_widgets.dart';
import 'qr_scan.dart';

/// "Choose your server" (boards ServerPicker and PhoneServerPicker, PAI-FE-011), opened by "Change" on the quiet
/// sign-in and sign-up pages. Lists the addresses this app used before (newest first, the one in use marked) and
/// takes a new one. Connect checks the address the same way the server editor does ([ServerAddress.parse], then
/// [testServerConnection]); only a server that answered is applied, unless the person chooses "Connect anyway".
/// [onConnect] is the app's own server switch (it saves the address and rebuilds the clients); this page then
/// closes. Nothing about accounts is stored here: only addresses.
class ServerPickerScreen extends StatefulWidget {
  const ServerPickerScreen({
    super.key,
    required this.currentUrl,
    required this.recent,
    required this.onConnect,
    this.client,
    this.scanner,
  });

  /// The address in use now.
  final String currentUrl;

  /// Addresses used before, newest first (may or may not include [currentUrl]).
  final List<String> recent;
  final Future<void> Function(String url) onConnect;

  /// Test seam: the HTTP client the connection check uses.
  final http.Client? client;

  /// Reads a QR code (the address another device shows on its "Add a device" page). Null = the camera scanner on
  /// Android and iOS, none elsewhere. Only the phone layout offers it, as on the PhoneServerPicker board.
  final QrScanner? scanner;

  @override
  State<ServerPickerScreen> createState() => _ServerPickerScreenState();
}

class _ServerPickerScreenState extends State<ServerPickerScreen> {
  final _address = TextEditingController();
  late String _selected = widget.currentUrl;
  bool _busy = false;
  String? _error;

  /// The address that failed the check, offered with "Connect anyway".
  String? _unchecked;

  List<String> get _servers => [widget.currentUrl, ...widget.recent.where((u) => u != widget.currentUrl)];

  @override
  void dispose() {
    _address.dispose();
    super.dispose();
  }

  QrScanner? get _scanner => widget.scanner ?? (qrScanSupported ? scanQrCode : null);

  /// "Scan QR code": the scanned text goes into the address field and through the same checks as typing it.
  Future<void> _scan() async {
    final scan = _scanner;
    if (scan == null) return;
    final text = await scan(context);
    if (!mounted || text == null || text.trim().isEmpty) return;
    setState(() => _address.text = text.trim());
    await _connect();
  }

  Future<void> _connect({bool skipCheck = false}) async {
    final typed = _address.text.trim();
    final String url;
    if (typed.isNotEmpty) {
      final parsed = ServerAddress.parse(typed);
      if (!parsed.ok) {
        setState(() {
          _error = parsed.error;
          _unchecked = null;
        });
        return;
      }
      url = parsed.address!.url;
    } else {
      url = _selected;
    }
    if (url == widget.currentUrl) {
      Navigator.of(context).maybePop();
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
      _unchecked = null;
    });
    if (!skipCheck) {
      final test = await testServerConnection(url, client: widget.client);
      if (!mounted) return;
      if (!test.ok) {
        setState(() {
          _busy = false;
          _error = test.message;
          _unchecked = url;
        });
        return;
      }
    }
    await widget.onConnect(url);
    if (!mounted) return;
    setState(() => _busy = false);
    Navigator.of(context).maybePop();
  }

  @override
  Widget build(BuildContext context) {
    final phone = paiIsPhone(context);
    final p = context.pai;

    Widget smallLabel(String text) => Padding(
      padding: EdgeInsets.only(bottom: 8, left: phone ? 4 : 0),
      child: Text(
        text,
        style: TextStyle(
          fontSize: phone ? 13 : 12.5,
          fontWeight: phone ? FontWeight.w500 : FontWeight.w600,
          color: phone ? p.muted : p.strong.withValues(alpha: 0.75),
        ),
      ),
    );

    final field = TextField(
      key: const Key('server-picker-address'),
      controller: _address,
      keyboardType: TextInputType.url,
      autocorrect: false,
      textInputAction: TextInputAction.go,
      onSubmitted: (_) => _connect(),
      // Typing an address un-chooses the remembered ones, so the radios show what Connect will use.
      onChanged: (_) => setState(() {
        _error = null;
        _unchecked = null;
      }),
      style: TextStyle(fontSize: 15.5, color: p.strong),
      decoration: quietAuthFieldDecoration(context, hint: 'https://pai.example.com', boxed: !phone),
    );

    final help = Text(
      'Your admin can give you the address.',
      textAlign: TextAlign.center,
      style: TextStyle(fontSize: phone ? 12.5 : 13, color: p.muted),
    );

    final body = Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      mainAxisSize: MainAxisSize.min,
      children: [
        QuietAuthBack(onTap: () => Navigator.of(context).maybePop()),
        SizedBox(height: phone ? 22 : 24),
        const QuietAuthHeading(
          title: 'Choose your server',
          subtitle: 'PAI runs on a server you control. Pick one you have used, or enter an address.',
        ),
        const SizedBox(height: 22),
        smallLabel('Recent'),
        for (final url in _servers) ...[
          _RecentServer(
            url: url,
            inUse: url == widget.currentUrl,
            selected: _address.text.trim().isEmpty && url == _selected,
            onTap: _busy
                ? null
                : () => setState(() {
                    _selected = url;
                    _address.clear();
                    _error = null;
                    _unchecked = null;
                  }),
          ),
          const SizedBox(height: 8),
        ],
        SizedBox(height: phone ? 16 : 12),
        if (phone)
          QuietAuthFields(fields: [('Server address', field)])
        else ...[
          Text(
            'Server address',
            style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: p.strong),
          ),
          const SizedBox(height: 6),
          field,
        ],
        if (_error != null) ...[
          const SizedBox(height: 14),
          QuietAuthError(key: const Key('server-picker-error'), message: _error!),
          if (_unchecked != null)
            Align(
              alignment: Alignment.centerLeft,
              child: QuietAuthLink(
                key: const Key('server-picker-anyway'),
                label: 'Connect anyway',
                onPressed: _busy ? null : () => _connect(skipCheck: true),
              ),
            ),
        ],
        SizedBox(height: phone ? 16 : 20),
        KeyedSubtree(
          key: const Key('server-picker-connect'),
          child: QuietAuthButton(label: _busy ? 'Connecting…' : 'Connect', onPressed: _busy ? null : _connect),
        ),
        if (phone && _scanner != null) ...[
          const SizedBox(height: 12),
          QuietScanButton(key: const Key('server-picker-scan'), onPressed: _busy ? null : _scan),
        ],
        if (!phone) ...[const SizedBox(height: 22), help],
      ],
    );

    return QuietAuthFrame(
      phoneTop: 24,
      phoneFooter: phone ? 'Your admin can give you the address.' : null,
      child: body,
    );
  }
}

/// One remembered server: a radio card on desktop (accent border when chosen), a row with a check on a phone.
class _RecentServer extends StatelessWidget {
  const _RecentServer({required this.url, required this.inUse, required this.selected, required this.onTap});

  final String url;
  final bool inUse;
  final bool selected;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    final host = QuietAuthServerCard.hostOf(url);
    final note = inUse ? 'In use now' : 'Used before';
    final radio = Container(
      width: 18,
      height: 18,
      decoration: BoxDecoration(
        shape: BoxShape.circle,
        border: Border.all(color: selected ? d.accent : d.hairlineStrong, width: selected ? 5 : 1.5),
      ),
    );
    return Semantics(
      button: true,
      selected: selected,
      label: '$host, $note',
      excludeSemantics: true,
      child: Material(
        color: d.raised,
        borderRadius: BorderRadius.circular(12),
        child: InkWell(
          key: Key('server-picker-recent-$host'),
          onTap: onTap,
          borderRadius: BorderRadius.circular(12),
          child: Container(
            padding: EdgeInsets.symmetric(horizontal: 14, vertical: phone ? 11 : 11),
            decoration: BoxDecoration(
              borderRadius: BorderRadius.circular(12),
              border: Border.all(
                color: !phone && selected ? d.accent : d.hairline,
                width: !phone && selected ? 1.2 : 1,
              ),
            ),
            child: Row(
              children: [
                if (phone) PaiTile(PaiGlyphs.server, color: PaiTileColors.grey, size: 28) else radio,
                SizedBox(width: phone ? 12 : 13),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        host,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
                      ),
                      Text(note, style: TextStyle(fontSize: 12.5, color: p.muted)),
                    ],
                  ),
                ),
                if (phone && selected) PaiIcon(PaiGlyphs.check, size: 18, color: d.accentText),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
