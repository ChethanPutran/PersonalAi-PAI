import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../../channels/channel_api.dart';
import '../../channels/channel_frames.dart';
import '../../channels/channel_session.dart';
import '../../channels/log_filter.dart';
import '../../models/device.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';
import 'start_log_sheet.dart';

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
    this.devices,
    this.thisDeviceId,
    this.deviceId,
    this.params,
    this.backLabel = 'Back',
  });

  final ChannelApi api;
  final ChannelSession session;
  final String title;

  /// Makes the same request again (a new channel with the same device and parameters). Null hides "Start again".
  final Future<ChannelSession> Function()? restart;
  final ChannelSocketFactory connect;

  /// The user's devices: the quiet desktop viewer shows the start form beside the lines to open another log.
  final List<DeviceInfo> Function()? devices;
  final String? thisDeviceId;

  /// The device and the request this log came from (the quiet header shows the device and the path).
  final String? deviceId;
  final Map<String, dynamic>? params;

  /// The quiet look's back link ("Devices" when opened from a device).
  final String backLabel;

  @override
  State<LogTailScreen> createState() => _LogTailScreenState();
}

class _LogTailScreenState extends State<LogTailScreen> {
  late ChannelSession _s = widget.session;
  late String _title = widget.title;
  late Future<ChannelSession> Function()? _restart = widget.restart;
  late String? _deviceId = widget.deviceId;
  late Map<String, dynamic>? _params = widget.params;
  int _formNonce = 0; // Cancel in the side form starts it afresh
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
    final make = _restart;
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

  /// The side form started another log: show it here instead of the current one.
  void _switchTo(ChannelSession next, StartedLog log) {
    _s.removeListener(_changed);
    _s.dispose();
    setState(() {
      _s = next;
      _title = log.title;
      _restart = log.restart;
      _deviceId = log.deviceId;
      _params = log.params;
      _follow = true;
      _restartError = null;
    });
    _attach(next);
  }

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _quiet(context);
    final s = _s;
    final all = s.lines;
    final result = _visible(all);
    final lines = result.lines;
    return HudScaffold(
      appBar: HudAppBar(
        title: _title,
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
      final again = _restart != null && s.endedReason != null && canStartAgain(s.endedReason!);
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

  // ------------------------------------------------------------ quiet look (boards LiveLogs, PhoneLiveLogs)

  String get _path => (_params?['path'] as String?) ?? _title;
  bool get _followFile => (_params?['follow'] as bool?) ?? true;

  String? get _deviceName {
    final id = _deviceId;
    if (id == null) return null;
    return widget.devices?.call().where((d) => d.id == id).map((d) => d.name).firstOrNull;
  }

  (String, Color) _quietState(BuildContext context) {
    final p = context.pai;
    final s = _s;
    return switch (s.phase) {
      SessionPhase.live =>
        s.paused ? ('Paused', p.amber) : (s.stateName == 'live' ? ('Live', p.green) : ('Starting', p.amber)),
      SessionPhase.connecting => ('Connecting', p.amber),
      SessionPhase.reconnecting => ('Reconnecting', p.amber),
      SessionPhase.ended => ('Ended', p.muted),
      SessionPhase.unsupported => ('Update needed', p.red),
      SessionPhase.lost => ('Offline', p.red),
    };
  }

  Widget _quietPill(BuildContext context) {
    final (label, color) = _quietState(context);
    return Container(
      key: const Key('live-chip'),
      padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 4),
      decoration: BoxDecoration(color: color.withValues(alpha: 0.13), borderRadius: BorderRadius.circular(20)),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          Container(
            width: 6,
            height: 6,
            decoration: BoxDecoration(color: color, shape: BoxShape.circle),
          ),
          const SizedBox(width: 6),
          Text(
            label,
            style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: color),
          ),
        ],
      ),
    );
  }

  /// A grey pill (Pause) or a red-text one (Stop), as on the board.
  Widget _quietAction(BuildContext context, String label, VoidCallback? onTap, {required Key key, bool red = false}) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    return Material(
      color: red && !phone ? p.red.withValues(alpha: 0.10) : (red ? Colors.transparent : d.field),
      shape: const StadiumBorder(),
      child: InkWell(
        key: key,
        customBorder: const StadiumBorder(),
        onTap: onTap,
        child: Container(
          height: phone ? 34 : 28,
          padding: EdgeInsets.symmetric(horizontal: phone ? 16 : 12),
          alignment: Alignment.center,
          child: Text(
            label,
            style: TextStyle(
              fontSize: phone ? 15 : 13,
              fontWeight: FontWeight.w600,
              color: onTap == null ? p.faint : (red ? p.red : p.strong),
            ),
          ),
        ),
      ),
    );
  }

  static const _ink = Color(0xFF111114);
  static final _lineHead = RegExp(
    r'^(\s*(?:\d{4}-\d\d-\d\d[T ])?\d\d:\d\d:\d\d(?:[.,]\d+)?Z?\s+)?(\[?(?:INFO|WARN(?:ING)?|ERROR|FATAL|CRITICAL|DEBUG|TRACE)\]?)?',
  );

  Color _quietLevelColor(LogLevel? level, {bool phone = false}) => switch (level) {
    LogLevel.error => const Color(0xFFF0605A),
    LogLevel.warn => const Color(0xFFF0B429),
    LogLevel.info => phone ? const Color(0xFFA0A0A8) : const Color(0xFF5AA2FF),
    LogLevel.debug => const Color(0xFF8A8A90),
    null => const Color(0xFFE8E8EA),
  };

  /// One line on the dark card: its time faint, its level coloured, the rest as is (search hits highlighted).
  Widget _quietLine(BuildContext context, String text) {
    final phone = paiIsPhone(context);
    final base = TextStyle(
      fontFamily: PaiFonts.mono,
      fontSize: phone ? 12.5 : 13,
      height: 1.55,
      color: const Color(0xFFE8E8EA),
    );
    final level = levelOf(text);
    final head = _lineHead.firstMatch(text);
    final time = head?.group(1) ?? '';
    final tag = head?.group(2) ?? '';
    final rest = text.substring(time.length + tag.length);
    final ranges = _compiled?.ranges(text) ?? const [];
    final spans = <TextSpan>[
      if (time.isNotEmpty)
        TextSpan(
          text: time,
          style: const TextStyle(color: Color(0xFF7C7C84)),
        ),
      if (tag.isNotEmpty)
        TextSpan(
          text: tag,
          style: TextStyle(
            color: _quietLevelColor(level, phone: phone),
            fontWeight: phone ? FontWeight.w400 : FontWeight.w700,
          ),
        ),
    ];
    if (ranges.isEmpty) {
      spans.add(TextSpan(text: rest));
    } else {
      // Highlights are computed on the whole line; only the part after the head is re-split.
      final offset = time.length + tag.length;
      var at = offset;
      for (final r in ranges) {
        final start = r.start < offset ? offset : r.start;
        if (r.end <= start) continue;
        if (start > at) spans.add(TextSpan(text: text.substring(at, start)));
        spans.add(
          TextSpan(
            text: text.substring(start, r.end),
            style: const TextStyle(backgroundColor: Color(0x66F0B429), fontWeight: FontWeight.w700),
          ),
        );
        at = r.end;
      }
      if (at < text.length) spans.add(TextSpan(text: text.substring(at)));
    }
    return Text.rich(
      TextSpan(style: base, children: spans),
      softWrap: _wrap,
      maxLines: _wrap ? null : 1,
      overflow: _wrap ? null : TextOverflow.clip,
    );
  }

  Widget _quietLines(BuildContext context, FilterResult result, int total) {
    final lines = result.lines;
    final phone = paiIsPhone(context);
    return Stack(
      children: [
        Positioned.fill(
          child: lines.isEmpty
              ? Center(
                  child: Text(
                    total > 0 && !_filter.isEmpty
                        ? 'No line matches.'
                        : (_s.ended ? 'No lines.' : 'Waiting for lines…'),
                    key: const Key('log-empty'),
                    style: const TextStyle(fontSize: 13, color: Color(0xFF8A8A90)),
                  ),
                )
              : ListView.builder(
                  key: const Key('log-list'),
                  controller: _scroll,
                  padding: EdgeInsets.symmetric(horizontal: phone ? 14 : 18, vertical: phone ? 14 : 16),
                  itemCount: lines.length,
                  itemBuilder: (_, i) => _quietLine(context, lines[i].text),
                ),
        ),
        if (!_follow && !_s.paused && lines.isNotEmpty)
          Positioned(
            right: 14,
            bottom: 14,
            child: PaiPillButton(
              key: const Key('jump-latest'),
              label: 'Latest',
              glyph: PaiGlyphs.arrowDown,
              onPressed: () {
                setState(() => _follow = true);
                if (_scroll.hasClients) _scroll.jumpTo(_scroll.position.maxScrollExtent);
              },
            ),
          ),
      ],
    );
  }

  Widget _quietLevels(BuildContext context, {bool phone = false}) {
    if (!phone) {
      return PaiSegments<LogLevel?>(
        value: _filter.minLevel,
        onChanged: (v) => _setFilter(_filter.copyWith(minLevel: v)),
        items: const [
          (null, 'All', Key('level-all')),
          (LogLevel.warn, 'Warnings+', Key('level-warn')),
          (LogLevel.error, 'Errors', Key('level-error')),
        ],
      );
    }
    final d = context.design;
    final p = context.pai;
    Widget chip(LogLevel? level, String label, Key key) {
      final on = _filter.minLevel == level;
      return Padding(
        padding: const EdgeInsets.only(right: 8),
        child: Material(
          color: on ? d.raised : d.field,
          shape: StadiumBorder(side: BorderSide(color: on ? d.hairlineStrong : Colors.transparent)),
          child: InkWell(
            key: key,
            customBorder: const StadiumBorder(),
            onTap: () => _setFilter(_filter.copyWith(minLevel: level)),
            child: Container(
              height: 34,
              padding: const EdgeInsets.symmetric(horizontal: 14),
              alignment: Alignment.center,
              child: Text(
                label,
                style: TextStyle(fontSize: 15, fontWeight: FontWeight.w500, color: on ? p.strong : p.muted),
              ),
            ),
          ),
        ),
      );
    }

    return Row(
      mainAxisSize: MainAxisSize.min,
      children: [chip(null, 'All', const Key('level-all')), chip(LogLevel.error, 'Errors', const Key('level-error'))],
    );
  }

  Widget _quietSearch(BuildContext context, {double? width}) {
    final d = context.design;
    final p = context.pai;
    final problem = _filter.problem;
    return SizedBox(
      width: width,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisSize: MainAxisSize.min,
        children: [
          Container(
            key: const Key('search-bar'),
            height: 30,
            padding: const EdgeInsets.only(left: 10, right: 4),
            decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(8)),
            child: Row(
              children: [
                PaiIcon(PaiGlyphs.search, size: 14, color: p.muted),
                const SizedBox(width: 8),
                Expanded(
                  child: TextField(
                    key: const Key('search-field'),
                    controller: _query,
                    style: TextStyle(fontSize: 13, color: p.strong),
                    decoration: InputDecoration(
                      isDense: true,
                      filled: false,
                      border: InputBorder.none,
                      enabledBorder: InputBorder.none,
                      focusedBorder: InputBorder.none,
                      hintText: _filter.regex ? 'Regular expression' : 'Search the lines',
                      hintStyle: TextStyle(fontSize: 13, color: p.faint),
                      contentPadding: const EdgeInsets.symmetric(vertical: 7),
                    ),
                    onChanged: (v) => _setFilter(_filter.copyWith(query: v)),
                  ),
                ),
                Tooltip(
                  message: 'Regular expression',
                  child: InkWell(
                    key: const Key('search-regex'),
                    borderRadius: BorderRadius.circular(6),
                    onTap: () => _setFilter(_filter.copyWith(regex: !_filter.regex)),
                    child: Container(
                      padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 3),
                      decoration: BoxDecoration(
                        color: _filter.regex ? d.selection : Colors.transparent,
                        borderRadius: BorderRadius.circular(6),
                      ),
                      child: Text('.*', style: PaiText.mono(size: 12, color: _filter.regex ? d.accentText : p.muted)),
                    ),
                  ),
                ),
              ],
            ),
          ),
          if (problem != null)
            Padding(
              padding: const EdgeInsets.only(top: 4),
              child: Text(problem, style: TextStyle(fontSize: 11.5, color: p.red)),
            ),
        ],
      ),
    );
  }

  Widget _quietTool(BuildContext context, PaiGlyph glyph, String label, VoidCallback? onTap, Key key) {
    final p = context.pai;
    return InkWell(
      key: key,
      borderRadius: BorderRadius.circular(6),
      onTap: onTap,
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 6),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            PaiIcon(glyph, size: 14, color: onTap == null ? p.faint : p.muted),
            const SizedBox(width: 6),
            Text(
              label,
              style: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: onTap == null ? p.faint : p.muted),
            ),
          ],
        ),
      ),
    );
  }

  Widget _quietCount(BuildContext context, FilterResult result, int total) {
    if (_filter.isEmpty || _filter.problem != null) return const SizedBox.shrink();
    return Text(
      '${result.lines.length} of $total lines${result.stoppedEarly ? ' (stopped: too slow, simplify the search)' : ''}',
      key: const Key('search-count'),
      style: TextStyle(fontSize: 12, color: context.pai.muted),
    );
  }

  Widget _quiet(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final s = _s;
    final all = s.lines;
    final result = _visible(all);
    final phone = paiIsPhone(context);
    final canPop = Navigator.of(context).canPop();
    final pause = _quietAction(
      context,
      s.paused ? 'Resume' : 'Pause',
      s.ended ? null : (s.paused ? s.resume : s.pause),
      key: const Key('pause'),
    );
    final stop = _quietAction(context, 'Stop', s.ended ? null : _stop, key: const Key('stop'), red: true);
    final where = _followFile ? 'following the end of the file' : 'the last lines of the file';
    if (phone) {
      final name = _path.split('/').where((x) => x.isNotEmpty).lastOrNull ?? _title;
      return Material(
        color: d.base,
        child: SafeArea(
          bottom: false,
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Padding(
                padding: const EdgeInsets.fromLTRB(20, 0, 12, 0),
                child: SizedBox(
                  height: 48,
                  child: Row(
                    children: [
                      if (canPop) _quietBack(context),
                      const Spacer(),
                      PaiIconButton(
                        key: const Key('search'),
                        glyph: PaiGlyphs.search,
                        tooltip: _searching ? 'Close search' : 'Search the lines',
                        onPressed: () {
                          setState(() => _searching = !_searching);
                          if (!_searching) {
                            _query.clear();
                            _setFilter(_filter.copyWith(query: ''));
                          }
                        },
                      ),
                    ],
                  ),
                ),
              ),
              Padding(
                padding: const EdgeInsets.fromLTRB(20, 2, 20, 0),
                child: Row(
                  children: [
                    Expanded(
                      child: Text(
                        name,
                        key: const Key('log-title'),
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: 19, fontWeight: FontWeight.w700, color: p.strong),
                      ),
                    ),
                    _quietPill(context),
                  ],
                ),
              ),
              Padding(
                padding: const EdgeInsets.fromLTRB(20, 4, 20, 0),
                child: Text(
                  [?_deviceName, _path].join(' · '),
                  key: const Key('log-where'),
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(fontSize: 13, color: p.muted),
                ),
              ),
              if (_searching) Padding(padding: const EdgeInsets.fromLTRB(20, 10, 20, 0), child: _quietSearch(context)),
              Padding(
                padding: const EdgeInsets.fromLTRB(20, 10, 20, 12),
                child: Row(children: [_quietLevels(context, phone: true), const Spacer(), pause]),
              ),
              ..._banners(context, s),
              Expanded(
                child: ColoredBox(color: _ink, child: _quietLines(context, result, all.length)),
              ),
              Container(
                padding: EdgeInsets.fromLTRB(16, 8, 8, 8 + MediaQuery.paddingOf(context).bottom),
                decoration: BoxDecoration(
                  color: d.base,
                  border: Border(top: BorderSide(color: d.hairline)),
                ),
                child: Row(
                  children: [
                    Expanded(
                      child: Text(
                        'Secrets matching your rules are blanked.',
                        style: TextStyle(fontSize: 13, color: p.muted),
                      ),
                    ),
                    stop,
                  ],
                ),
              ),
            ],
          ),
        ),
      );
    }
    final wide = MediaQuery.sizeOf(context).width >= PaiBreakpoints.desktop && widget.devices != null;
    return Material(
      color: d.base,
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Expanded(
            child: Column(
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
                      if (canPop) ...[
                        PaiIconButton(
                          key: const Key('log-back'),
                          glyph: PaiGlyphs.chevronLeft,
                          tooltip: 'Back to ${widget.backLabel}',
                          onPressed: () => Navigator.of(context).maybePop(),
                        ),
                        const SizedBox(width: 12),
                      ],
                      Expanded(
                        child: Column(
                          mainAxisAlignment: MainAxisAlignment.center,
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              _path,
                              key: const Key('log-title'),
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: PaiText.mono(
                                size: 14,
                                color: p.strong,
                              ).copyWith(fontWeight: FontWeight.w700, height: 1.25),
                            ),
                            Text(
                              [?_deviceName, where].join(' · '),
                              key: const Key('log-where'),
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: TextStyle(fontSize: 12, color: p.muted, height: 1.3),
                            ),
                          ],
                        ),
                      ),
                      _quietPill(context),
                      const SizedBox(width: 10),
                      pause,
                      const SizedBox(width: 8),
                      stop,
                    ],
                  ),
                ),
                ..._banners(context, s),
                Padding(
                  padding: const EdgeInsets.fromLTRB(20, 16, 20, 10),
                  child: Row(
                    children: [
                      _quietLevels(context),
                      const SizedBox(width: 10),
                      _quietSearch(context, width: 220),
                      const SizedBox(width: 10),
                      Expanded(child: _quietCount(context, result, all.length)),
                      _quietTool(
                        context,
                        PaiGlyphs.menu,
                        _wrap ? 'Wrap lines' : 'No wrap',
                        () => setState(() => _wrap = !_wrap),
                        const Key('wrap'),
                      ),
                      const SizedBox(width: 6),
                      _quietTool(
                        context,
                        PaiGlyphs.copy,
                        'Copy',
                        result.lines.isEmpty ? null : _copy,
                        const Key('copy'),
                      ),
                    ],
                  ),
                ),
                Expanded(
                  child: Padding(
                    padding: const EdgeInsets.symmetric(horizontal: 20),
                    child: ClipRRect(
                      borderRadius: BorderRadius.circular(12),
                      child: ColoredBox(color: _ink, child: _quietLines(context, result, all.length)),
                    ),
                  ),
                ),
                Padding(
                  padding: const EdgeInsets.fromLTRB(20, 10, 20, 14),
                  child: Text(
                    'Secrets are masked before lines leave the device, but masking is not a guarantee.',
                    style: TextStyle(fontSize: 12, color: p.muted),
                  ),
                ),
              ],
            ),
          ),
          if (wide)
            Container(
              key: const Key('log-side'),
              width: 320,
              decoration: BoxDecoration(
                color: d.grouped,
                border: Border(left: BorderSide(color: d.hairline)),
              ),
              child: SingleChildScrollView(
                padding: const EdgeInsets.fromLTRB(20, 26, 20, 20),
                child: StartLogDialog(
                  key: ValueKey('log-form-${_s.channelId}-$_formNonce'),
                  api: widget.api,
                  devices: widget.devices!,
                  thisDeviceId: widget.thisDeviceId,
                  connect: widget.connect,
                  initialDeviceId: _deviceId,
                  initialPath: _params?['path'] as String?,
                  onStarted: _switchTo,
                  onCancel: () => setState(() => _formNonce++),
                ),
              ),
            ),
        ],
      ),
    );
  }

  Widget _quietBack(BuildContext context) {
    final d = context.design;
    final label = widget.backLabel;
    return Semantics(
      button: true,
      label: 'Back to ${widget.backLabel}',
      excludeSemantics: true,
      child: InkWell(
        key: const Key('log-back'),
        borderRadius: BorderRadius.circular(8),
        onTap: () => Navigator.of(context).maybePop(),
        child: SizedBox(
          height: 44,
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              PaiIcon(PaiGlyphs.chevronLeft, size: 22, color: d.accentText, strokeWidth: 2.2),
              const SizedBox(width: 2),
              Text(
                label,
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.w500, color: d.accentText),
              ),
            ],
          ),
        ),
      ),
    );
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
