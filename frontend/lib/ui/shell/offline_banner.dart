import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';

import '../../device/device_connection_service.dart';
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';

/// The quiet look's "Can't reach your PAI server" banner (boards StatesError / PhoneStatesError, PAI-FE-011).
///
/// Shown above the tab's page while the app's link to the server is down, but only after it was up once in this
/// session (so a slow first connect does not flash it) and only once it has been down for [grace]. Retry asks the
/// connection to try now instead of waiting for its next backoff step. The HUD look shows nothing: it keeps its own
/// status indicators.
///
/// When another copy of the app took over this device's connection it says that instead, in both looks (nothing
/// reconnects by itself then), and the button takes the connection back.
class QuietOfflineBanner extends StatefulWidget {
  const QuietOfflineBanner({
    super.key,
    required this.state,
    required this.lastConnectedAt,
    required this.onRetry,
    this.grace = const Duration(seconds: 3),
  });

  final ValueListenable<DeviceConnectionState> state;
  final DateTime? Function() lastConnectedAt;
  final Future<void> Function() onRetry;
  final Duration grace;

  @override
  State<QuietOfflineBanner> createState() => _QuietOfflineBannerState();
}

class _QuietOfflineBannerState extends State<QuietOfflineBanner> {
  static const _replacedHint = 'Only one copy can be connected on this device.';

  bool _shown = false;
  bool _retrying = false;
  Timer? _grace;

  @override
  void initState() {
    super.initState();
    widget.state.addListener(_changed);
    _changed();
  }

  @override
  void didUpdateWidget(QuietOfflineBanner old) {
    super.didUpdateWidget(old);
    if (old.state != widget.state) {
      old.state.removeListener(_changed);
      widget.state.addListener(_changed);
      _changed();
    }
  }

  @override
  void dispose() {
    widget.state.removeListener(_changed);
    _grace?.cancel();
    super.dispose();
  }

  void _changed() {
    final down = widget.state.value != DeviceConnectionState.connected && widget.lastConnectedAt() != null;
    if (!down) {
      _grace?.cancel();
      _grace = null;
      if (_shown && mounted) setState(() => _shown = false);
      return;
    }
    if (_shown) {
      setState(() {}); // the reason may have changed (lost, then replaced)
      return;
    }
    if (_grace != null) return;
    _grace = Timer(widget.grace, () {
      _grace = null;
      if (mounted && widget.state.value != DeviceConnectionState.connected) setState(() => _shown = true);
    });
  }

  Future<void> _retry() async {
    setState(() => _retrying = true);
    try {
      await widget.onRetry();
    } finally {
      if (mounted) setState(() => _retrying = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final replaced = widget.state.value == DeviceConnectionState.replaced;
    if (!_shown || (d.brackets && !replaced)) return const SizedBox.shrink();
    final title = replaced ? 'PAI is open in another window' : 'Can’t reach your PAI server';
    final p = context.pai;
    final phone = paiIsPhone(context);
    final at = widget.lastConnectedAt();
    final since = at == null ? null : TimeOfDay.fromDateTime(at.toLocal()).format(context);
    final tint = Color.alphaBlend(p.amber.withValues(alpha: d.isDark ? 0.16 : 0.13), d.base);
    final retry = PaiPillButton(
      key: const Key('offline-retry'),
      label: _retrying ? 'Trying…' : (replaced ? 'Use here' : 'Retry'),
      filled: false,
      outlined: true,
      radius: phone ? 18 : 8,
      height: phone ? 36 : 30,
      onPressed: _retrying ? null : _retry,
    );
    return Semantics(
      liveRegion: true,
      container: true,
      child: Container(
        key: const Key('offline-banner'),
        width: double.infinity,
        padding: EdgeInsets.symmetric(horizontal: 20, vertical: phone ? 10 : 9),
        decoration: BoxDecoration(
          color: tint,
          border: Border(bottom: BorderSide(color: d.hairline)),
        ),
        child: Row(
          children: [
            if (!phone) ...[PaiIcon(PaiGlyphs.wifiOff, size: 17, color: p.amber), const SizedBox(width: 12)],
            Expanded(
              child: phone
                  ? Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        Text(
                          title,
                          style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
                        ),
                        if (replaced)
                          Text(_replacedHint, style: TextStyle(fontSize: 13, color: p.muted))
                        else if (since != null)
                          Text('Using saved data from $since', style: TextStyle(fontSize: 13, color: p.muted)),
                      ],
                    )
                  : Text.rich(
                      TextSpan(
                        children: [
                          TextSpan(
                            text: '$title. ',
                            style: TextStyle(fontWeight: FontWeight.w600, color: p.strong),
                          ),
                          TextSpan(
                            text: replaced
                                ? _replacedHint
                                : [
                                    if (since != null) 'Using saved data from $since.',
                                    'New requests will wait until it’s back.',
                                  ].join(' '),
                          ),
                        ],
                      ),
                      style: TextStyle(fontSize: 13, color: p.muted),
                    ),
            ),
            const SizedBox(width: 12),
            retry,
          ],
        ),
      ),
    );
  }
}
