import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../../channels/channel_api.dart';
import '../../channels/channel_frames.dart';
import '../../channels/channel_session.dart';
import '../../channels/log_filter.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';

/// A live (or saved) log from a file on one of your devices: follow, pause, wrap, copy, and a clear Stop.
/// Lines are masked for common secrets before they leave the device; masking reduces accidents, it is not a guarantee.
class LogTailScreen extends StatefulWidget {
  const LogTailScreen({
    super.key,
    required this.api,
    required this.session,
    required this.title,
    this.restart,
    this.connect = connectWebSocket,
  });

  final ChannelApi api;
  final ChannelSession session;
  final String title;

  /// Makes the same request again (a new channel with the same device and parameters). Null hides "Start again".
  final Future<ChannelSession> Function()? restart;
  final ChannelSocketFactory connect;

  @override
  State<LogTailScreen> createState() => _LogTailScreenState();
}

class _LogTailScreenState extends State<LogTailScreen> {
  late ChannelSession _s = widget.session;
  final _scroll = ScrollController();
  bool _follow = true;
  bool _wrap = true;
  bool _restarting = false;
  bool _searching = false;
  LogFilter _filter = const LogFilter();
  final _query = TextEditingController();
  CompiledLogFilter? _compiled; // null while the query is unusable (then the lines are shown unfiltered)
  FilterResult? _result;
  Object? _resultFor; // (lines identity, length, filter) the cached result belongs to
  String? _restartError;

  @override
  void initState() {
    super.initState();
    _attach(_s);
    _scroll.addListener(_onScroll);
  }

  void _attach(ChannelSession s) {
    s.addListener(_changed);
    unawaited(s.start());
  }

  void _onScroll() {
    if (!_scroll.hasClients) return;
    final atEnd = _scroll.position.maxScrollExtent - _scroll.offset < 40;
    if (atEnd != _follow) setState(() => _follow = atEnd);
  }

  void _changed() {
    if (!mounted) return;
    setState(() {});
    if (_follow && !_s.paused) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (_scroll.hasClients) _scroll.jumpTo(_scroll.position.maxScrollExtent);
      });
    }
  }

  @override
  void dispose() {
    _s.removeListener(_changed);
    _s.dispose();
    _scroll.dispose();
    _query.dispose();
    super.dispose();
  }

  Future<void> _stop() async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (c) => AlertDialog(
        title: const Text('Stop this log?'),
        content: const Text('The device stops reading the file for everyone watching it.'),
        actions: [
          TextButton(onPressed: () => Navigator.pop(c, false), child: const Text('Keep watching')),
          FilledButton(
            key: const Key('confirm-stop'),
            onPressed: () => Navigator.pop(c, true),
            child: const Text('Stop'),
          ),
        ],
      ),
    );
    if (ok == true) await _s.stop();
  }

  Future<void> _startAgain() async {
    final make = widget.restart;
    if (make == null) return;
    setState(() {
      _restarting = true;
      _restartError = null;
    });
    try {
      final next = await make();
      _s.removeListener(_changed);
      _s.dispose();
      _s = next;
      _follow = true;
      _attach(next);
    } catch (e) {
      _restartError = refusalFrom(e).message;
    }
    if (mounted) setState(() => _restarting = false);
  }

  void _setFilter(LogFilter f) {
    setState(() {
      _filter = f;
      _compiled = f.compile();
      _resultFor = null;
    });
  }

  /// The lines to show: filtered once per change of lines or filter, never per frame.
  FilterResult _visible(List<LogLine> lines) {
    final key = Object.hash(identityHashCode(lines), lines.length, lines.isEmpty ? 0 : lines.last.seq, _filter);
    if (_resultFor != key || _result == null) {
      final c = _compiled;
      _result = (c == null || _filter.isEmpty) ? FilterResult(lines, total: lines.length) : c.apply(lines);
      _resultFor = key;
    }
    return _result!;
  }

  Future<void> _copy() async {
    final shown = _visible(_s.lines).lines;
    await Clipboard.setData(ClipboardData(text: shown.map((l) => l.text).join('\n')));
    if (mounted) {
      ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Copied the lines on screen.')));
    }
  }

  @override
  Widget build(BuildContext context) {
    final s = _s;
    final all = s.lines;
    final result = _visible(all);
    final lines = result.lines;
    return HudScaffold(
      appBar: HudAppBar(
        title: widget.title,
        actions: [
          Padding(
            padding: const EdgeInsets.only(right: PaiSpacing.xs),
            child: Center(child: _LiveChip(session: s)),
          ),
          HudIconButton(
            key: const Key('pause'),
            tooltip: s.paused ? 'Resume' : 'Pause',
            icon: s.paused ? Icons.play_arrow : Icons.pause,
            onPressed: s.ended ? null : (s.paused ? s.resume : s.pause),
          ),
          HudIconButton(
            key: const Key('wrap'),
            tooltip: _wrap ? 'Do not wrap lines' : 'Wrap lines',
            icon: Icons.wrap_text,
            onPressed: () => setState(() => _wrap = !_wrap),
          ),
          HudIconButton(
            key: const Key('search'),
            tooltip: _searching ? 'Close search' : 'Search and filter',
            icon: _searching ? Icons.search_off : Icons.search,
            onPressed: () {
              setState(() => _searching = !_searching);
              if (!_searching) {
                _query.clear();
                _setFilter(const LogFilter());
              }
            },
          ),
          HudIconButton(
            key: const Key('copy'),
            tooltip: 'Copy',
            icon: Icons.copy,
            onPressed: lines.isEmpty ? null : _copy,
          ),
          HudIconButton(
            key: const Key('stop'),
            tooltip: 'Stop',
            icon: Icons.stop_circle_outlined,
            onPressed: s.ended ? null : _stop,
          ),
        ],
      ),
      body: Column(
        children: [
          ..._banners(context, s),
          if (_searching) _searchBar(context, result, all.length),
          Expanded(
            child: Stack(
              children: [
                lines.isEmpty
                    ? Center(
                        child: Text(
                          all.isNotEmpty && !_filter.isEmpty
                              ? 'No line matches.'
                              : (s.ended ? 'No lines.' : 'Waiting for lines…'),
                          key: const Key('log-empty'),
                          style: TextStyle(color: context.pai.muted),
                        ),
                      )
                    : ListView.builder(
                        key: const Key('log-list'),
                        controller: _scroll,
                        padding: const EdgeInsets.symmetric(horizontal: PaiSpacing.sm, vertical: PaiSpacing.xs),
                        itemCount: lines.length,
                        itemBuilder: (_, i) => _lineWidget(context, lines[i].text),
                      ),
                if (!_follow && !s.paused && lines.isNotEmpty)
                  Positioned(
                    right: PaiSpacing.md,
                    bottom: PaiSpacing.md,
                    child: FloatingActionButton.small(
                      key: const Key('jump-latest'),
                      tooltip: 'Jump to the latest line',
                      onPressed: () {
                        setState(() => _follow = true);
                        if (_scroll.hasClients) _scroll.jumpTo(_scroll.position.maxScrollExtent);
                      },
                      child: const Icon(Icons.vertical_align_bottom),
                    ),
                  ),
              ],
            ),
          ),
          Padding(
            padding: const EdgeInsets.all(PaiSpacing.xs),
            child: Text(
              'Secrets are masked before lines leave the device, but masking is not a guarantee.',
              textAlign: TextAlign.center,
              style: TextStyle(fontSize: 11, color: context.pai.muted),
            ),
          ),
        ],
      ),
    );
  }

  Widget _lineWidget(BuildContext context, String text) {
    final base = TextStyle(
      fontFamily: 'monospace',
      fontSize: 12.5,
      height: 1.35,
      color: _levelColor(context, levelOf(text)),
    );
    final ranges = _compiled?.ranges(text) ?? const [];
    final wrap = _wrap;
    if (ranges.isEmpty) {
      return Text(
        text,
        softWrap: wrap,
        maxLines: wrap ? null : 1,
        overflow: wrap ? null : TextOverflow.ellipsis,
        style: base,
      );
    }
    final spans = <TextSpan>[];
    var at = 0;
    for (final r in ranges) {
      if (r.start > at) spans.add(TextSpan(text: text.substring(at, r.start)));
      spans.add(
        TextSpan(
          text: text.substring(r.start, r.end),
          style: const TextStyle(backgroundColor: Color(0x66FFC107), fontWeight: FontWeight.w700),
        ),
      );
      at = r.end;
    }
    if (at < text.length) spans.add(TextSpan(text: text.substring(at)));
    return Text.rich(
      TextSpan(style: base, children: spans),
      softWrap: wrap,
      maxLines: wrap ? null : 1,
      overflow: wrap ? null : TextOverflow.ellipsis,
    );
  }

  Color? _levelColor(BuildContext context, LogLevel? level) => switch (level) {
    LogLevel.error => Theme.of(context).colorScheme.error,
    LogLevel.warn => Colors.orange,
    LogLevel.debug => context.pai.muted,
    _ => null,
  };

  Widget _searchBar(BuildContext context, FilterResult result, int total) {
    final problem = _filter.problem;
    return Container(
      key: const Key('search-bar'),
      color: Theme.of(context).colorScheme.surfaceContainerHighest,
      padding: const EdgeInsets.symmetric(horizontal: PaiSpacing.sm, vertical: PaiSpacing.xs),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Expanded(
                child: TextField(
                  key: const Key('search-field'),
                  controller: _query,
                  autofocus: true,
                  decoration: InputDecoration(
                    isDense: true,
                    hintText: _filter.regex ? 'Regular expression' : 'Search the lines',
                    errorText: problem,
                    errorMaxLines: 2,
                  ),
                  onChanged: (v) => _setFilter(_filter.copyWith(query: v)),
                ),
              ),
              Tooltip(
                message: 'Regular expression',
                child: FilterChip(
                  key: const Key('search-regex'),
                  label: const Text('.*'),
                  selected: _filter.regex,
                  onSelected: (v) => _setFilter(_filter.copyWith(regex: v)),
                ),
              ),
            ],
          ),
          const SizedBox(height: PaiSpacing.xs),
          Wrap(
            spacing: PaiSpacing.xs,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              for (final (key, label, level) in [
                ('level-all', 'All', null),
                ('level-warn', 'Warnings+', LogLevel.warn),
                ('level-error', 'Errors', LogLevel.error),
              ])
                ChoiceChip(
                  key: Key(key),
                  label: Text(label),
                  selected: _filter.minLevel == level,
                  onSelected: (_) => _setFilter(_filter.copyWith(minLevel: level)),
                ),
              Text(
                _filter.isEmpty || problem != null
                    ? '$total lines'
                    : '${result.lines.length} of $total lines${result.stoppedEarly ? ' (stopped: too slow, simplify the search)' : ''}',
                key: const Key('search-count'),
                style: TextStyle(fontSize: 12, color: context.pai.muted),
              ),
            ],
          ),
        ],
      ),
    );
  }

  List<Widget> _banners(BuildContext context, ChannelSession s) {
    final out = <Widget>[];
    Widget banner(Key key, IconData icon, String text, {Widget? action, bool warn = false}) => Container(
      key: key,
      width: double.infinity,
      color: (warn
          ? Theme.of(context).colorScheme.errorContainer
          : Theme.of(context).colorScheme.surfaceContainerHighest),
      padding: const EdgeInsets.symmetric(horizontal: PaiSpacing.md, vertical: PaiSpacing.xs),
      child: Row(
        children: [
          Icon(icon, size: 16),
          const SizedBox(width: PaiSpacing.sm),
          Expanded(child: Text(text, style: const TextStyle(fontSize: 12.5))),
          ?action,
        ],
      ),
    );
    if (s.phase == SessionPhase.reconnecting) {
      out.add(
        banner(
          const Key('banner-reconnecting'),
          Icons.sync,
          s.problem ?? 'Reconnecting… lines you missed are filled in when it is back.',
        ),
      );
    }
    if (s.phase == SessionPhase.unsupported) {
      out.add(
        banner(
          const Key('banner-unsupported'),
          Icons.system_update,
          s.endedMessage ?? 'Update the app to view this stream.',
          warn: true,
        ),
      );
    }
    if (s.phase == SessionPhase.lost) {
      out.add(
        banner(const Key('banner-lost'), Icons.cloud_off, s.problem ?? 'Lost the connection to this log.', warn: true),
      );
    }
    if (s.phase == SessionPhase.ended) {
      final again = widget.restart != null && s.endedReason != null && canStartAgain(s.endedReason!);
      out.add(
        banner(
          const Key('banner-ended'),
          Icons.info_outline,
          '${s.endedMessage ?? closedHeadline(s.endedReason ?? '')}${_restartError != null ? '\n$_restartError' : ''}',
          action: again
              ? TextButton(
                  key: const Key('start-again'),
                  onPressed: _restarting ? null : _startAgain,
                  child: const Text('Start again'),
                )
              : null,
        ),
      );
    }
    final skipped = s.droppedByDevice + s.missedLines;
    if (skipped > 0) {
      out.add(banner(const Key('banner-dropped'), Icons.speed, '$skipped lines were skipped to keep up with the log.'));
    }
    if (s.rotations > 0) {
      out.add(
        banner(const Key('banner-rotated'), Icons.autorenew, 'The log file was rotated; following the new file.'),
      );
    }
    if (s.paused) {
      out.add(
        banner(
          const Key('banner-paused'),
          Icons.pause_circle_outline,
          'Paused. ${s.newWhilePaused} new lines are waiting.',
        ),
      );
    }
    return out;
  }
}

class _LiveChip extends StatelessWidget {
  const _LiveChip({required this.session});
  final ChannelSession session;

  @override
  Widget build(BuildContext context) {
    final (label, color) = switch (session.phase) {
      SessionPhase.live => (
        session.paused ? 'PAUSED' : (session.stateName == 'live' ? 'LIVE' : 'STARTING'),
        Colors.green,
      ),
      SessionPhase.connecting => ('CONNECTING', Colors.orange),
      SessionPhase.reconnecting => ('RECONNECTING', Colors.orange),
      SessionPhase.ended => ('ENDED', Colors.grey),
      SessionPhase.unsupported => ('UNSUPPORTED', Colors.red),
      SessionPhase.lost => ('OFFLINE', Colors.red),
    };
    return Container(
      key: const Key('live-chip'),
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
      decoration: BoxDecoration(
        border: Border.all(color: color),
        borderRadius: BorderRadius.circular(10),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          Icon(Icons.circle, size: 8, color: color),
          const SizedBox(width: 4),
          Text(
            label,
            style: TextStyle(fontSize: 11, color: color, fontWeight: FontWeight.w600),
          ),
        ],
      ),
    );
  }
}
