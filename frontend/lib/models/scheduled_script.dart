/// The action of a schedule that runs a script (PAI-ORCH-045, 5.6). Only the server makes one.
const String kScriptAction = 'script.run';

/// The "device" of a step PAI does itself.
const String kPaiItself = 'self';

/// One step of a scheduled script, as the user reads it before approving.
class ScriptStep {
  const ScriptStep({required this.title, this.device, this.open = const {}, this.uses = const []});

  final String title;

  /// Where it runs: a device id, [kPaiItself], or null for a notification that goes wherever the user is then.
  final String? device;

  /// What every run works out, by parameter, as the script writes it.
  final Map<String, String> open;

  /// Numbers (from 1) of the steps whose results it uses.
  final List<int> uses;

  static ScriptStep? _tryParse(Object? j) {
    if (j is! Map || j['title'] is! String) return null;
    final open = j['open'];
    final uses = j['uses'];
    return ScriptStep(
      title: j['title'] as String,
      device: j['device']?.toString(),
      open: open is Map ? {for (final e in open.entries) '${e.key}': '${e.value}'} : const {},
      uses: uses is List ? uses.whereType<int>().toList() : const [],
    );
  }
}

/// What a schedule with the action [kScriptAction] does: its steps in words, and the script itself.
class ScheduledScript {
  const ScheduledScript({required this.steps, required this.text});

  final List<ScriptStep> steps;
  final String text;

  /// The script in the parameters the server sends. A script the server could not read has no steps and no text.
  factory ScheduledScript.fromParameters(Map<String, dynamic> parameters) {
    final steps = parameters['steps'];
    return ScheduledScript(
      steps: steps is List ? steps.map(ScriptStep._tryParse).nonNulls.toList() : const [],
      text: parameters['script']?.toString() ?? '',
    );
  }

  /// The devices it works on, each once.
  List<String> get devices => {
    for (final s in steps)
      if (s.device != null && s.device != kPaiItself) s.device!,
  }.toList();
}
