/// The quiet look's Terminal (boards Terminal and PhoneTerminal, PAI-FE-011).
///
/// A page in the Devices tab for ONE device. Before a session: the account password is typed again (the backend's
/// rule) next to what a session can and cannot do. While live: the shell fills a dark card, the header shows how long
/// the session has run and an End session button. The phone adds the keys a phone keyboard lacks (Esc, Tab, Ctrl,
/// Alt, arrows) and a command line. Leaving the page closes the shell, like the HUD screen.
library;

import 'dart:async';

import 'package:flutter/material.dart';
import 'package:xterm/xterm.dart';

import '../../channels/channel_api.dart' show ChannelRefusal;
import '../../models/device.dart';
import '../../terminal/terminal_api.dart';
import '../../terminal/terminal_session.dart';
import '../devices/devices_quiet.dart' show deviceTile;
import '../tasks/activity_quiet.dart' show activityPill;
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';

/// The shell's colours: the same dark card in both light and dark, close to the board.
const quietTerminalTheme = TerminalTheme(
  cursor: Color(0xFFE8E8EA),
  selection: Color(0x664C8DFF),
  foreground: Color(0xFFE8E8EA),
  background: Color(0xFF111114),
  black: Color(0xFF1C1C1F),
  red: Color(0xFFF0605A),
  green: Color(0xFF4CD07A),
  yellow: Color(0xFFF0B429),
  blue: Color(0xFF5AA2FF),
  magenta: Color(0xFFC78BF0),
  cyan: Color(0xFF4CC9D6),
  white: Color(0xFFE8E8EA),
  brightBlack: Color(0xFF8A8A90),
  brightRed: Color(0xFFFF7B74),
  brightGreen: Color(0xFF6BE095),
  brightYellow: Color(0xFFFFCB57),
  brightBlue: Color(0xFF7DB6FF),
  brightMagenta: Color(0xFFD9A6F7),
  brightCyan: Color(0xFF6FD9E4),
  brightWhite: Color(0xFFFFFFFF),
  searchHitBackground: Color(0xFFFFFF2B),
  searchHitBackgroundCurrent: Color(0xFF31FF26),
  searchHitForeground: Color(0xFF000000),
);

const _ink = Color(0xFF111114);

/// "04:12", "1:02:09": how long a session has been open.
String sessionClock(Duration d) {
  String two(int n) => n.toString().padLeft(2, '0');
  final h = d.inHours;
  final m = d.inMinutes.remainder(60);
  final s = d.inSeconds.remainder(60);
  return h > 0 ? '$h:${two(m)}:${two(s)}' : '${two(m)}:${two(s)}';
}

/// Applies a held Ctrl or Alt to the first character of [text] (Ctrl+C = "\x03", Alt+x = ESC x).
String withModifiers(String text, {bool ctrl = false, bool alt = false}) {
  if (text.isEmpty || (!ctrl && !alt)) return text;
  var first = text[0];
  if (ctrl) {
    final c = first.toUpperCase().codeUnitAt(0);
    if (c >= 0x40 && c <= 0x5F) first = String.fromCharCode(c & 0x1F);
  }
  if (alt) first = '\x1b$first';
  return first + text.substring(1);
}

class QuietTerminal extends StatefulWidget {
  const QuietTerminal({
    super.key,
    required this.api,
    required this.device,
    this.connect = connectTerminalSocket,
    this.onBack,
    this.backLabel = 'Devices',
  });

  final TerminalApi api;
  final DeviceInfo device;
  final TerminalSocketFactory connect;
  final VoidCallback? onBack;
  final String backLabel;

  @override
  State<QuietTerminal> createState() => _QuietTerminalState();
}

class _QuietTerminalState extends State<QuietTerminal> {
  final _password = TextEditingController();
  final _command = TextEditingController();
  TerminalSession? _session;
  bool _busy = false;
  bool _offerSwitch = false;
  String? _error;
  DateTime? _liveSince;
  Timer? _ticker;
  bool _ctrl = false;
  bool _alt = false;

  @override
  void dispose() {
    _ticker?.cancel();
    _session?.removeListener(_onSession);
    _session?.dispose();
    _password.dispose();
    _command.dispose();
    super.dispose();
  }

  void _onSession() {
    final s = _session;
    if (s == null || !mounted) return;
    if (s.isLive && _liveSince == null) {
      _liveSince = PaiClock.now();
      _ticker = Timer.periodic(const Duration(seconds: 1), (_) {
        if (mounted) setState(() {});
      });
    }
    if (s.phase == TerminalPhase.ended) _ticker?.cancel();
    setState(() {});
  }

  Future<void> _open() async {
    if (_password.text.isEmpty) {
      setState(() => _error = 'Enter your password.');
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
      _offerSwitch = false;
    });
    try {
      final opened = await widget.api.open(widget.device.id, _password.text);
      _password.clear();
      if (!mounted) return;
      _session?.removeListener(_onSession);
      _session?.dispose();
      _ticker?.cancel();
      final s = TerminalSession(api: widget.api, opened: opened, connect: widget.connect);
      s.addListener(_onSession);
      setState(() {
        _session = s;
        _liveSince = null;
      });
      // After the first frame the view has its size, so the shell starts at the right width.
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted && _session == s) s.start();
      });
    } on ChannelRefusal catch (r) {
      if (mounted) {
        setState(() {
          _error = r.message;
          _offerSwitch = isSwitchOff(r);
        });
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _turnOn() async {
    setState(() => _busy = true);
    try {
      await widget.api.setAccess(widget.device.id, true);
      if (mounted) {
        setState(() {
          _offerSwitch = false;
          _error = null;
        });
      }
    } on ChannelRefusal catch (r) {
      if (mounted) setState(() => _error = r.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  bool get _live => _session?.isLive ?? false;
  bool get _ended => _session?.phase == TerminalPhase.ended;
  bool get _showForm => _session == null || _ended;

  void _send(String text) {
    final s = _session;
    if (s == null || _ended) return;
    s.terminal.textInput(withModifiers(text, ctrl: _ctrl, alt: _alt));
    if (_ctrl || _alt) {
      setState(() {
        _ctrl = false;
        _alt = false;
      });
    }
  }

  void _key(TerminalKey key) {
    final s = _session;
    if (s == null || _ended) return;
    s.terminal.keyInput(key, ctrl: _ctrl, alt: _alt);
    if (_ctrl || _alt) {
      setState(() {
        _ctrl = false;
        _alt = false;
      });
    }
  }

  void _submitCommand() {
    _send('${_command.text}\r');
    _command.clear();
  }

  (String, Color) _state(BuildContext context) {
    final p = context.pai;
    final s = _session;
    if (s == null) return ('Not open', p.muted);
    return switch (s.phase) {
      TerminalPhase.connecting => ('Connecting', p.amber),
      TerminalPhase.live => ('Connected', p.green),
      TerminalPhase.ended => ('Closed', p.muted),
    };
  }

  String get _elapsed => sessionClock(_liveSince == null ? Duration.zero : PaiClock.now().difference(_liveSince!));

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    return Material(
      color: phone ? (_showForm ? d.grouped : d.base) : d.base,
      child: phone ? SafeArea(bottom: false, child: _phone(context)) : _desktop(context),
    );
  }

  // ---------------------------------------------------------------- desktop

  Widget _desktop(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final (label, color) = _state(context);
    final (glyph, tileColor) = deviceTile(widget.device);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Container(
          height: 52,
          padding: const EdgeInsets.only(left: 18, right: 20),
          decoration: BoxDecoration(
            border: Border(bottom: BorderSide(color: d.hairline)),
          ),
          child: Row(
            children: [
              if (widget.onBack != null) ...[
                PaiIconButton(
                  key: const Key('terminal-back'),
                  glyph: PaiGlyphs.chevronLeft,
                  tooltip: 'Back to ${widget.backLabel}',
                  onPressed: widget.onBack,
                ),
                const SizedBox(width: 10),
              ],
              PaiTile(glyph, color: tileColor, size: 26),
              const SizedBox(width: 10),
              Flexible(
                child: Text(
                  'Terminal on ${widget.device.name}',
                  key: const Key('terminal-title'),
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
                ),
              ),
              const SizedBox(width: 10),
              KeyedSubtree(key: const Key('terminal-status'), child: activityPill(context, label, color)),
              const Spacer(),
              if (_live) ...[
                Text(
                  'Session $_elapsed · ends after 15 min idle',
                  key: const Key('terminal-clock'),
                  style: TextStyle(fontSize: 12.5, color: p.muted),
                ),
                const SizedBox(width: 12),
                _endButton(context, 'End session'),
              ],
            ],
          ),
        ),
        Expanded(
          child: Padding(
            padding: const EdgeInsets.fromLTRB(24, 20, 24, 24),
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Expanded(child: _darkCard(context)),
                const SizedBox(width: 20),
                SizedBox(
                  width: 290,
                  child: ListView(
                    children: [
                      if (_showForm) ...[_formCard(context), const SizedBox(height: 12)],
                      _rulesCard(context),
                    ],
                  ),
                ),
              ],
            ),
          ),
        ),
      ],
    );
  }

  Widget _darkCard(BuildContext context) {
    final s = _session;
    return ClipRRect(
      borderRadius: BorderRadius.circular(12),
      child: Container(
        color: _ink,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Container(
              height: 36,
              padding: const EdgeInsets.symmetric(horizontal: 14),
              decoration: const BoxDecoration(
                border: Border(bottom: BorderSide(color: Color(0x1FFFFFFF))),
              ),
              child: Row(
                children: [
                  const PaiIcon(PaiGlyphs.terminal, size: 14, color: Color(0xFFA0A0A8)),
                  const SizedBox(width: 8),
                  Expanded(
                    child: Text(
                      s == null
                          ? 'Shell on ${widget.device.name}'
                          : 'Shell on ${widget.device.name} · ${s.terminal.viewWidth} × ${s.terminal.viewHeight}',
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: const TextStyle(fontSize: 12, color: Color(0xFFA0A0A8)),
                    ),
                  ),
                  const Text(
                    'Nothing typed or printed is stored',
                    style: TextStyle(fontSize: 12, color: Color(0xFFA0A0A8)),
                  ),
                ],
              ),
            ),
            Expanded(child: _shell(context)),
          ],
        ),
      ),
    );
  }

  Widget _shell(BuildContext context) {
    final s = _session;
    if (s == null) {
      return const Center(
        key: Key('terminal-empty'),
        child: Padding(
          padding: EdgeInsets.all(24),
          child: Text(
            'Enter your password to open a terminal.',
            textAlign: TextAlign.center,
            style: TextStyle(fontSize: 13, color: Color(0xFF8A8A90)),
          ),
        ),
      );
    }
    return TerminalView(
      s.terminal,
      key: const Key('terminal-view'),
      theme: quietTerminalTheme,
      textStyle: TerminalStyle(fontSize: paiIsPhone(context) ? 13 : 13.5, height: 1.5, fontFamily: PaiFonts.mono),
      autofocus: true,
      backgroundOpacity: 1,
      padding: const EdgeInsets.fromLTRB(16, 12, 16, 12),
    );
  }

  Widget _endButton(BuildContext context, String label) {
    final p = context.pai;
    final d = context.design;
    final phone = paiIsPhone(context);
    return Material(
      color: phone ? p.red.withValues(alpha: 0.14) : d.raised,
      shape: phone
          ? const StadiumBorder()
          : RoundedRectangleBorder(
              borderRadius: BorderRadius.circular(8),
              side: BorderSide(color: d.hairlineStrong),
            ),
      child: InkWell(
        key: const Key('terminal-close'),
        customBorder: phone ? const StadiumBorder() : null,
        borderRadius: phone ? null : BorderRadius.circular(8),
        onTap: () => _session?.closeSession(),
        child: Container(
          height: phone ? 34 : 30,
          padding: const EdgeInsets.symmetric(horizontal: 13),
          alignment: Alignment.center,
          child: Text(
            label,
            style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w600, color: p.red),
          ),
        ),
      ),
    );
  }

  Widget _formCard(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: d.grouped,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: d.hairline),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(
            _ended ? 'Session closed' : 'Before a session starts',
            style: TextStyle(fontSize: 14.5, fontWeight: FontWeight.w600, color: p.strong),
          ),
          const SizedBox(height: 6),
          Text(
            _ended
                ? '${_session?.endReason ?? 'The session ended.'} Enter your password to open a new one.'
                : 'Enter your password to open a terminal. Ends after 15 min without input.',
            key: const Key('terminal-intro'),
            style: TextStyle(fontSize: 13, height: 1.45, color: p.muted),
          ),
          const SizedBox(height: 14),
          Text(
            'Password',
            style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.strong),
          ),
          const SizedBox(height: 6),
          TextField(
            key: const Key('terminal-password'),
            controller: _password,
            obscureText: true,
            enabled: !_busy,
            onSubmitted: (_) => _open(),
            style: TextStyle(fontSize: 14, color: p.strong),
            decoration: InputDecoration(
              isDense: true,
              hintText: 'Your account password',
              hintStyle: TextStyle(fontSize: 14, color: p.faint),
              filled: true,
              fillColor: d.raised,
              contentPadding: const EdgeInsets.symmetric(horizontal: 11, vertical: 11),
              border: OutlineInputBorder(
                borderRadius: BorderRadius.circular(8),
                borderSide: BorderSide(color: d.hairlineStrong),
              ),
              enabledBorder: OutlineInputBorder(
                borderRadius: BorderRadius.circular(8),
                borderSide: BorderSide(color: d.hairlineStrong),
              ),
              focusedBorder: OutlineInputBorder(
                borderRadius: BorderRadius.circular(8),
                borderSide: BorderSide(color: d.accent, width: 1.5),
              ),
            ),
          ),
          if (_error != null) ...[
            const SizedBox(height: 8),
            Text(
              _error!,
              key: const Key('terminal-error'),
              style: TextStyle(fontSize: 12.5, color: p.red),
            ),
          ],
          if (_offerSwitch) ...[
            const SizedBox(height: 4),
            Align(
              alignment: Alignment.centerLeft,
              child: TextButton(
                key: const Key('terminal-turn-on'),
                onPressed: _busy ? null : _turnOn,
                style: TextButton.styleFrom(padding: EdgeInsets.zero, foregroundColor: d.accentText),
                child: const Text('Turn terminal on for this device'),
              ),
            ),
          ],
          const SizedBox(height: 12),
          SizedBox(
            height: paiIsPhone(context) ? 44 : 32,
            child: PaiPillButton(
              key: const Key('terminal-open'),
              label: _busy ? 'Opening…' : 'Open terminal',
              radius: 8,
              height: paiIsPhone(context) ? 44 : 32,
              onPressed: _busy || !widget.device.connected ? null : _open,
            ),
          ),
          if (!widget.device.connected) ...[
            const SizedBox(height: 8),
            Text(
              '${widget.device.name} is offline. A terminal opens only while it is connected.',
              key: const Key('terminal-offline'),
              style: TextStyle(fontSize: 12.5, color: p.muted),
            ),
          ],
        ],
      ),
    );
  }

  Widget _rulesCard(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    Widget rule(PaiGlyph glyph, String text) => Padding(
      padding: const EdgeInsets.symmetric(vertical: 10),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Padding(
            padding: const EdgeInsets.only(top: 1),
            child: PaiIcon(glyph, size: 15, color: d.accentText),
          ),
          const SizedBox(width: 10),
          Expanded(
            child: Text(text, style: TextStyle(fontSize: 12.5, height: 1.45, color: p.muted)),
          ),
        ],
      ),
    );
    final rules = [
      rule(PaiGlyphs.shield, 'Only works while Terminal is switched on for this device in Devices.'),
      rule(PaiGlyphs.clock, 'Ends when you leave, the device disconnects, after 15 min idle, or after 8 hours.'),
      rule(PaiGlyphs.plus, 'Runs as your user on ${widget.device.name}. Chat, automations and agents cannot open it.'),
    ];
    return Container(
      key: const Key('terminal-rules'),
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 6),
      decoration: BoxDecoration(
        color: d.grouped,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: d.hairline),
      ),
      child: Column(
        children: [
          for (var i = 0; i < rules.length; i++) ...[
            if (i > 0) Divider(height: 1, thickness: 1, indent: 25, color: d.hairline),
            rules[i],
          ],
        ],
      ),
    );
  }

  // ---------------------------------------------------------------- phone

  Widget _phone(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final (label, color) = _state(context);
    final header = Container(
      color: d.base,
      padding: const EdgeInsets.fromLTRB(20, 0, 10, 12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SizedBox(
            height: 48,
            child: Row(
              children: [
                if (widget.onBack != null) _backLink(context),
                const Spacer(),
                if (_live) _endButton(context, 'End'),
              ],
            ),
          ),
          Padding(
            padding: const EdgeInsets.only(right: 10),
            child: Row(
              children: [
                Expanded(
                  child: Text(
                    widget.device.name,
                    key: const Key('terminal-title'),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: 19, fontWeight: FontWeight.w700, color: p.strong),
                  ),
                ),
                KeyedSubtree(key: const Key('terminal-status'), child: activityPill(context, label, color)),
              ],
            ),
          ),
          const SizedBox(height: 4),
          Text(
            _live ? '$_elapsed · ends after 15 min idle · nothing is stored' : 'Terminal · nothing is stored',
            key: const Key('terminal-clock'),
            style: TextStyle(fontSize: 13, color: p.muted),
          ),
        ],
      ),
    );
    if (_showForm) {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          header,
          Expanded(
            child: ListView(
              padding: const EdgeInsets.fromLTRB(16, 16, 16, 28),
              children: [_formCard(context), const SizedBox(height: 12), _rulesCard(context)],
            ),
          ),
        ],
      );
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        header,
        Expanded(
          child: ColoredBox(color: _ink, child: _shell(context)),
        ),
        Container(
          color: d.base,
          child: SingleChildScrollView(
            scrollDirection: Axis.horizontal,
            padding: const EdgeInsets.fromLTRB(12, 10, 12, 6),
            child: Row(
              children: [
                _keyCap(context, 'Esc', () => _key(TerminalKey.escape)),
                _keyCap(context, 'Tab', () => _key(TerminalKey.tab)),
                _keyCap(context, 'Ctrl', () => setState(() => _ctrl = !_ctrl), key: const Key('key-ctrl'), held: _ctrl),
                _keyCap(context, 'Alt', () => setState(() => _alt = !_alt), key: const Key('key-alt'), held: _alt),
                _keyCap(context, '↑', () => _key(TerminalKey.arrowUp)),
                _keyCap(context, '↓', () => _key(TerminalKey.arrowDown)),
                _keyCap(context, '←', () => _key(TerminalKey.arrowLeft)),
                _keyCap(context, '→', () => _key(TerminalKey.arrowRight)),
              ],
            ),
          ),
        ),
        Container(
          color: d.base,
          padding: EdgeInsets.fromLTRB(12, 4, 12, 10 + MediaQuery.paddingOf(context).bottom),
          child: Row(
            children: [
              PaiIcon(PaiGlyphs.terminal, size: 20, color: p.muted),
              const SizedBox(width: 10),
              Expanded(
                child: TextField(
                  key: const Key('terminal-command'),
                  controller: _command,
                  enabled: _live,
                  autocorrect: false,
                  enableSuggestions: false,
                  textInputAction: TextInputAction.send,
                  onSubmitted: (_) => _submitCommand(),
                  style: PaiText.mono(size: 14, color: p.strong),
                  decoration: InputDecoration(
                    isDense: true,
                    hintText: 'Type a command',
                    hintStyle: PaiText.mono(size: 14, color: p.faint),
                    filled: true,
                    fillColor: d.raised,
                    contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 11),
                    border: OutlineInputBorder(
                      borderRadius: BorderRadius.circular(10),
                      borderSide: BorderSide(color: d.hairlineStrong),
                    ),
                    enabledBorder: OutlineInputBorder(
                      borderRadius: BorderRadius.circular(10),
                      borderSide: BorderSide(color: d.hairlineStrong),
                    ),
                    disabledBorder: OutlineInputBorder(
                      borderRadius: BorderRadius.circular(10),
                      borderSide: BorderSide(color: d.hairline),
                    ),
                    focusedBorder: OutlineInputBorder(
                      borderRadius: BorderRadius.circular(10),
                      borderSide: BorderSide(color: d.accent, width: 1.5),
                    ),
                  ),
                ),
              ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _keyCap(BuildContext context, String label, VoidCallback onTap, {Key? key, bool held = false}) {
    final d = context.design;
    final p = context.pai;
    return Padding(
      padding: const EdgeInsets.only(right: 7),
      child: Material(
        color: held ? d.selection : d.raised,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(8),
          side: BorderSide(color: held ? d.accent : d.hairlineStrong),
        ),
        child: InkWell(
          key: key ?? Key('key-$label'),
          borderRadius: BorderRadius.circular(8),
          onTap: _live ? onTap : null,
          child: Container(
            constraints: const BoxConstraints(minWidth: 46),
            height: 44,
            padding: const EdgeInsets.symmetric(horizontal: 10),
            alignment: Alignment.center,
            child: Text(
              label,
              style: TextStyle(fontSize: 14.5, fontWeight: FontWeight.w600, color: held ? d.accentText : p.strong),
            ),
          ),
        ),
      ),
    );
  }

  Widget _backLink(BuildContext context) {
    final d = context.design;
    return Semantics(
      button: true,
      label: 'Back to ${widget.backLabel}',
      excludeSemantics: true,
      child: InkWell(
        key: const Key('terminal-back'),
        borderRadius: BorderRadius.circular(8),
        onTap: widget.onBack,
        child: SizedBox(
          height: 44,
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              PaiIcon(PaiGlyphs.chevronLeft, size: 22, color: d.accentText, strokeWidth: 2.2),
              const SizedBox(width: 2),
              Text(
                widget.backLabel,
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.w500, color: d.accentText),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
