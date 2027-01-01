import 'package:flutter/material.dart';

import '../../models/scheduled_script.dart';
import '../../schedules/script_versions.dart';
import '../theme/theme.dart';

// What a scheduled script does (PAI-ORCH-045, 5.7): its steps in words with their devices, the script itself, what
// changed since an earlier version, and what the last run printed. Used by both looks, in the list, the history, the
// editor and the approval dialog.

/// The name of a device by its id.
typedef DeviceName = String Function(String id);

/// Why a script has no form in the editor.
const String kScriptChangeHint =
    'To change what it does, ask PAI for a new one in the chat. You approve that one anew.';

/// What the server sends when it cannot read a stored script.
const String kScriptUnreadable = 'This script cannot be read any more. Delete it and ask PAI for it again.';

/// The devices a script works on, by name; "PAI" when it needs none.
String scriptDevicesLabel(ScheduledScript script, DeviceName name) {
  final devices = script.devices;
  return devices.isEmpty ? 'PAI' : devices.map(name).join(', ');
}

String _where(String? device, DeviceName name) => switch (device) {
  null => 'wherever you are then',
  kPaiItself => 'PAI itself',
  final id => 'on ${name(id)}',
};

/// "step 3", "steps 1 and 2", "steps 1, 2 and 4".
String _stepNumbers(List<int> numbers) {
  if (numbers.length == 1) return 'step ${numbers.single}';
  return 'steps ${numbers.sublist(0, numbers.length - 1).join(', ')} and ${numbers.last}';
}

/// The steps in words, numbered: what each does, where, and what it works out or takes from an earlier step.
class ScriptStepsView extends StatelessWidget {
  const ScriptStepsView({super.key, required this.script, required this.deviceName});
  final ScheduledScript script;
  final DeviceName deviceName;

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    if (script.steps.isEmpty) {
      return Text(kScriptUnreadable, style: TextStyle(fontSize: 13, height: 1.4, color: p.amber));
    }
    final small = TextStyle(fontSize: 12.5, height: 1.4, color: p.muted);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        for (final (i, step) in script.steps.indexed)
          Padding(
            key: Key('script-step-${i + 1}'),
            padding: EdgeInsets.only(top: i == 0 ? 0 : 8),
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                SizedBox(
                  width: 24,
                  child: Text('${i + 1}.', style: TextStyle(fontSize: 13.5, color: p.muted)),
                ),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(step.title, style: TextStyle(fontSize: 13.5, height: 1.35, color: p.strong)),
                      Text(
                        [
                          _where(step.device, deviceName),
                          if (step.uses.isNotEmpty) 'uses the result of ${_stepNumbers(step.uses)}',
                        ].join(' · '),
                        style: small,
                      ),
                      for (final e in step.open.entries)
                        Text('${e.key}: ${e.value}', style: PaiText.mono(size: 11.5, color: p.muted)),
                    ],
                  ),
                ),
              ],
            ),
          ),
      ],
    );
  }
}

/// Text as it is, on the code background.
class _Code extends StatelessWidget {
  const _Code({required this.child});
  final Widget child;

  @override
  Widget build(BuildContext context) => Container(
    width: double.infinity,
    padding: const EdgeInsets.all(PaiSpacing.sm),
    decoration: BoxDecoration(
      color: context.pai.codeBg,
      borderRadius: BorderRadius.circular(PaiRadii.sm),
      border: Border.all(color: context.design.hairline),
    ),
    child: child,
  );
}

/// The script behind "Show the script". [open]: shown from the start (the approval is for exactly this text).
class ScriptTextView extends StatefulWidget {
  const ScriptTextView(this.text, {super.key, this.open = false});
  final String text;
  final bool open;

  @override
  State<ScriptTextView> createState() => _ScriptTextViewState();
}

class _ScriptTextViewState extends State<ScriptTextView> {
  late bool _open = widget.open;

  @override
  Widget build(BuildContext context) {
    if (widget.text.isEmpty) return const SizedBox.shrink();
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        TextButton.icon(
          key: const Key('script-toggle'),
          style: TextButton.styleFrom(
            foregroundColor: context.design.accentText,
            padding: const EdgeInsets.only(right: PaiSpacing.sm),
          ),
          onPressed: () => setState(() => _open = !_open),
          icon: Icon(_open ? Icons.expand_less : Icons.expand_more, size: 18),
          label: Text(_open ? 'Hide the script' : 'Show the script'),
        ),
        if (_open)
          _Code(
            child: Text(
              widget.text.trimRight(),
              key: const Key('script-text'),
              style: PaiText.mono(size: 12, color: context.pai.strong).copyWith(height: 1.45),
            ),
          ),
      ],
    );
  }
}

/// Two versions of a script line by line: lines only in the old one with "-", lines only in the new one with "+".
class ScriptChangesView extends StatelessWidget {
  const ScriptChangesView(this.lines, {super.key});
  final List<(LineChange, String)> lines;

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    final style = PaiText.mono(size: 12, color: p.strong).copyWith(height: 1.45);
    return _Code(
      child: Column(
        key: const Key('script-changes'),
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          for (final (change, line) in lines)
            switch (change) {
              LineChange.same => Text('  $line', style: style.copyWith(color: p.muted)),
              LineChange.added => _changed('+ $line', 'new: $line', p.green, style),
              LineChange.removed => _changed('- $line', 'gone: $line', p.red, style),
            },
        ],
      ),
    );
  }

  Widget _changed(String text, String spoken, Color color, TextStyle style) => ColoredBox(
    color: color.withValues(alpha: 0.12),
    child: Text(
      text,
      semanticsLabel: spoken,
      style: style.copyWith(color: color),
    ),
  );
}

/// What the last run printed, as plain text: it can hold somebody else's words.
class LastRunSaid extends StatelessWidget {
  const LastRunSaid(this.text, {super.key});
  final String text;

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      Text('What the last run printed', style: TextStyle(fontSize: 13, color: context.pai.muted)),
      const SizedBox(height: 4),
      _Code(
        child: Text(
          text,
          key: const Key('last-run-said'),
          style: PaiText.mono(size: 12, color: context.pai.strong),
        ),
      ),
    ],
  );
}

/// A scheduled script on a page: the steps, the script behind a button, and what the last run printed.
class ScheduledScriptView extends StatelessWidget {
  const ScheduledScriptView({super.key, required this.script, required this.deviceName, this.said});
  final ScheduledScript script;
  final DeviceName deviceName;

  /// `Schedule.lastRunSaid`; nothing is shown for null or an empty text.
  final String? said;

  @override
  Widget build(BuildContext context) {
    final words = said?.trim() ?? '';
    return Column(
      key: const Key('scheduled-script'),
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        ScriptStepsView(script: script, deviceName: deviceName),
        ScriptTextView(script.text),
        if (words.isNotEmpty) ...[const SizedBox(height: PaiSpacing.sm), LastRunSaid(words)],
      ],
    );
  }
}
