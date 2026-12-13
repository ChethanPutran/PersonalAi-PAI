import 'package:flutter/material.dart';
import 'package:xterm/xterm.dart';

import '../../terminal/terminal_session.dart';

/// A live shell on one of your devices. Closing the screen closes the shell.
class TerminalScreen extends StatefulWidget {
  const TerminalScreen({super.key, required this.session, required this.deviceName});
  final TerminalSession session;
  final String deviceName;

  @override
  State<TerminalScreen> createState() => _TerminalScreenState();
}

class _TerminalScreenState extends State<TerminalScreen> {
  @override
  void initState() {
    super.initState();
    // After the first frame the view has reported its size, so the shell starts at the right width.
    WidgetsBinding.instance.addPostFrameCallback((_) => widget.session.start());
  }

  @override
  void dispose() {
    widget.session.dispose();
    super.dispose();
  }

  Widget _key(String label, VoidCallback onTap, {Key? key}) => Padding(
    padding: const EdgeInsets.symmetric(horizontal: 2),
    child: OutlinedButton(
      key: key,
      style: OutlinedButton.styleFrom(
        minimumSize: const Size(44, 36),
        padding: const EdgeInsets.symmetric(horizontal: 10),
      ),
      onPressed: onTap,
      child: Text(label),
    ),
  );

  @override
  Widget build(BuildContext context) {
    final t = widget.session.terminal;
    return ListenableBuilder(
      listenable: widget.session,
      builder: (_, _) {
        final live = widget.session.isLive;
        final ended = widget.session.phase == TerminalPhase.ended;
        return Scaffold(
          appBar: AppBar(
            title: Text('Terminal · ${widget.deviceName}'),
            actions: [
              Padding(
                padding: const EdgeInsets.only(right: 8),
                child: Center(
                  child: Text(
                    ended ? 'Closed' : (live ? 'Connected' : 'Connecting…'),
                    key: const ValueKey('terminal-status'),
                  ),
                ),
              ),
              if (!ended)
                IconButton(
                  key: const ValueKey('terminal-close'),
                  tooltip: 'Close session',
                  icon: const Icon(Icons.power_settings_new),
                  onPressed: widget.session.closeSession,
                ),
            ],
          ),
          body: SafeArea(
            child: Column(
              children: [
                Expanded(
                  child: TerminalView(t, autofocus: true, backgroundOpacity: 1, padding: const EdgeInsets.all(6)),
                ),
                // Keys a phone keyboard does not have.
                SingleChildScrollView(
                  scrollDirection: Axis.horizontal,
                  padding: const EdgeInsets.symmetric(vertical: 4, horizontal: 4),
                  child: Row(
                    children: [
                      _key('Esc', () => t.keyInput(TerminalKey.escape)),
                      _key('Tab', () => t.keyInput(TerminalKey.tab)),
                      _key('Ctrl+C', () => t.textInput('\x03'), key: const ValueKey('key-ctrl-c')),
                      _key('Ctrl+D', () => t.textInput('\x04')),
                      _key('↑', () => t.keyInput(TerminalKey.arrowUp)),
                      _key('↓', () => t.keyInput(TerminalKey.arrowDown)),
                      _key('←', () => t.keyInput(TerminalKey.arrowLeft)),
                      _key('→', () => t.keyInput(TerminalKey.arrowRight)),
                    ],
                  ),
                ),
              ],
            ),
          ),
        );
      },
    );
  }
}
