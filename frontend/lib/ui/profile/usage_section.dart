import 'package:flutter/material.dart';

import '../../profile/account_service.dart';
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';

const _months = [
  'January',
  'February',
  'March',
  'April',
  'May',
  'June',
  'July',
  'August',
  'September',
  'October',
  'November',
  'December',
];

/// `$6.20`; whole amounts without cents when [short] (`$10`).
String formatUsd(double v, {bool short = false}) =>
    short && v == v.roundToDouble() ? '\$${v.toStringAsFixed(0)}' : '\$${v.toStringAsFixed(2)}';

/// "Usage" in Settings (boards Settings and PhoneSettings, PAI-FE-011): what this account's requests to the models
/// cost this month, against the monthly limit an admin set (or the server's default), from `GET /account/usage`.
/// Read only: the limit is the admin's to change.
class UsageSection extends StatefulWidget {
  const UsageSection({super.key, required this.service});
  final AccountService service;

  @override
  State<UsageSection> createState() => _UsageSectionState();
}

class _UsageSectionState extends State<UsageSection> {
  AccountUsage? _usage;
  String? _error;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    setState(() => _error = null);
    try {
      final u = await widget.service.getUsage();
      if (mounted) setState(() => _usage = u);
    } catch (e) {
      if (mounted) setState(() => _error = accountErrorMessage(e));
    }
  }

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    final u = _usage;
    if (_error != null && u == null) {
      return PaiNote(
        _error!,
        key: const Key('usage-error'),
        lead: 'Could not load your usage.',
        tone: PaiNoteTone.bad,
        action: PaiPillButton(label: 'Try again', filled: false, onPressed: _load),
      );
    }
    if (u == null) {
      return const Padding(
        padding: EdgeInsets.symmetric(vertical: 24),
        child: Center(child: CircularProgressIndicator(strokeWidth: 2)),
      );
    }
    if (!u.tracked) {
      return const PaiNote(
        'This server does not keep usage figures, so there is nothing to show.',
        key: Key('usage-off'),
      );
    }
    final start = u.periodStart;
    final end = u.periodEnd;
    final month = start == null ? 'This month' : '${_months[start.month - 1]} ${start.year}';
    final hint = switch (u.limitSource) {
      'account' => 'Set by your admin for your account',
      'default' => 'The server’s limit for every account',
      _ => null,
    };
    final fraction = u.fraction;
    final barColor = u.exceeded ? p.red : ((fraction ?? 0) >= 0.8 ? p.amber : context.design.accent);
    final bar = Padding(
      key: const Key('usage-bar'),
      padding: const EdgeInsets.fromLTRB(14, 12, 14, 12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Expanded(
                child: Text(
                  'Model use',
                  style: TextStyle(fontSize: 15, fontWeight: FontWeight.w500, color: p.strong),
                ),
              ),
              Text(
                fraction == null ? 'No limit' : '${(fraction * 100).round()}%',
                style: TextStyle(fontSize: 15, color: p.muted),
              ),
            ],
          ),
          if (fraction != null) ...[const SizedBox(height: 8), _Bar(fraction: fraction, color: barColor)],
          const SizedBox(height: 8),
          Row(
            children: [
              Expanded(
                child: Text(
                  '${formatUsd(u.usedUsd)} used',
                  key: const Key('usage-used'),
                  style: TextStyle(fontSize: 13, color: p.muted),
                ),
              ),
              if (u.limitUsd != null)
                Text(
                  '${formatUsd(u.limitUsd!)} limit',
                  key: const Key('usage-limit'),
                  style: TextStyle(fontSize: 13, color: p.muted),
                ),
            ],
          ),
          if (hint != null) ...[
            const SizedBox(height: 2),
            Text(hint, style: TextStyle(fontSize: 12.5, color: p.faint)),
          ],
        ],
      ),
    );
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (u.exceeded) ...[
          const PaiNote(
            'Chat and agents are paused until next month. Slash commands still work. Ask your admin if you need more.',
            key: Key('usage-exceeded'),
            lead: 'You reached your monthly limit.',
            tone: PaiNoteTone.warn,
          ),
          const SizedBox(height: 16),
        ],
        PaiGroupLabel(month),
        const SizedBox(height: 8),
        PaiGroup(
          dividerIndent: 14,
          children: [
            bar,
            PaiRow(
              key: const Key('usage-requests'),
              title: 'Requests to the models',
              trailing: Text('${u.calls}', style: TextStyle(fontSize: 15, color: p.muted)),
            ),
            if (end != null)
              PaiRow(
                title: 'Starts again',
                trailing: Text('${end.day} ${_months[end.month - 1]}', style: TextStyle(fontSize: 15, color: p.muted)),
              ),
          ],
        ),
        const SizedBox(height: 8),
        PaiFootnote(
          u.unlimited
              ? 'Your account has no monthly limit. Costs are what the models charge for your requests.'
              : 'When the limit is reached, chat and agents pause until next month. Slash commands still work.'
                    '${u.unpricedCalls > 0 ? ' ${u.unpricedCalls} requests had no known price and are not counted.' : ''}',
        ),
      ],
    );
  }
}

/// "Usage this month  $3.40 of $10" with a bar under it: the phone Settings row (board PhoneSettings). Loads its own
/// figures; shows nothing until they arrive or when the server keeps none.
class UsageSummaryRow extends StatefulWidget {
  const UsageSummaryRow({super.key, required this.service, this.onTap});
  final AccountService service;
  final VoidCallback? onTap;

  @override
  State<UsageSummaryRow> createState() => _UsageSummaryRowState();
}

class _UsageSummaryRowState extends State<UsageSummaryRow> {
  AccountUsage? _usage;

  @override
  void initState() {
    super.initState();
    widget.service.getUsage().then((u) {
      if (mounted) setState(() => _usage = u);
    }, onError: (Object _) {});
  }

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    final u = _usage;
    final value = u == null || !u.tracked
        ? ''
        : u.limitUsd == null
        ? formatUsd(u.usedUsd)
        : '${formatUsd(u.usedUsd)} of ${formatUsd(u.limitUsd!, short: true)}';
    final fraction = u?.fraction;
    return InkWell(
      key: const Key('settings-open-usage'),
      onTap: widget.onTap,
      child: Padding(
        padding: const EdgeInsets.fromLTRB(14, 12, 14, 12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text('Usage this month', style: TextStyle(fontSize: 16, color: p.strong)),
                ),
                Text(
                  value,
                  key: const Key('settings-usage-value'),
                  style: TextStyle(fontSize: 15, color: p.muted),
                ),
              ],
            ),
            if (fraction != null) ...[
              const SizedBox(height: 8),
              _Bar(fraction: fraction, color: u!.exceeded ? p.red : context.design.accent),
            ],
          ],
        ),
      ),
    );
  }
}

class _Bar extends StatelessWidget {
  const _Bar({required this.fraction, required this.color});
  final double fraction;
  final Color color;

  @override
  Widget build(BuildContext context) => ClipRRect(
    borderRadius: BorderRadius.circular(3),
    child: SizedBox(
      height: 6,
      child: Stack(
        fit: StackFit.expand,
        children: [
          ColoredBox(color: context.design.hairline),
          FractionallySizedBox(
            alignment: Alignment.centerLeft,
            widthFactor: fraction,
            child: ColoredBox(color: color),
          ),
        ],
      ),
    ),
  );
}
