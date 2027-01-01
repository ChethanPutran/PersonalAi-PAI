import 'package:flutter/material.dart';

import '../../../plugins/permissions/permission_models.dart';
import '../../widgets/pai/pai.dart';

/// Plain words for an approval (the quiet look's dialog, sheet, inline card and Activity pane; PAI-FE-011 boards
/// Approval / PhoneApproval): the question ("Run a shell command on Desk Linux?"), the thing being approved (the
/// command, else the parameters), the risk label and an icon. Built only from what the server sent; an unknown
/// capability reads "Run <capability>".

/// What a capability does, as the start of a question, by capability id or its family (the part before the dot).
const Map<String, String> _actions = {
  'shell.exec': 'Run a shell command',
  'files.delete': 'Delete files',
  'files.write': 'Write a file',
  'files.move': 'Move files',
  'files.copy': 'Copy files',
  'files.read': 'Read a file',
  'transfer.send': 'Send a file',
  'camera.capture': 'Take a photo',
  'camera': 'Use the camera',
  'audio.record': 'Record audio',
  'screen': 'Look at the screen',
  'input': 'Control the keyboard and mouse',
  'computer': 'Control the computer',
  'process.kill': 'Stop a process',
  'docker.start': 'Start a container',
  'docker.stop': 'Stop a container',
  'docker.restart': 'Restart a container',
  'notification.send': 'Send a notification',
  'document.generate_image': 'Make a picture',
  'document.generate_audio': 'Make an audio clip',
  'document.generate_video': 'Make a video',
  'image.describe': 'Send a picture to the vision model',
  'web': 'Read a web page',
  'clipboard': 'Use the clipboard',
};

String _action(String capability) {
  final exact = _actions[capability];
  if (exact != null) return exact;
  final family = capability.split('.').first;
  return _actions[family] ?? 'Run $capability';
}

/// "Run a shell command on Desk Linux?"; without a device name, without "on ...".
String approvalQuestion(ConfirmationRequest r) {
  if (r.places.isNotEmpty) return 'PAI wants to read';
  if (r.facts.isNotEmpty) {
    return '${r.facts.first.valuePreview}: ${r.capability.split('.').last.replaceAll('_', ' ')}?';
  }
  final device = r.deviceName;
  return '${_action(r.capability)}${device == null || device.isEmpty ? '' : ' on $device'}?';
}

/// What to show in a box: the shell command (and the folder it runs in), for a connected service everything it gets, or null.
String? approvalSubject(ConfirmationRequest r) {
  if (r.places.isNotEmpty) return [for (final p in r.places) '${p.deviceName}: ${p.text}'].join('\n');
  if (r.facts.isNotEmpty) {
    return [
      for (final x in [...r.facts, ...r.parametersSummary]) '${x.name}: ${x.valuePreview}',
    ].join('\n');
  }
  for (final p in r.parametersSummary) {
    if (p.name == 'command' || p.name == 'cmd') {
      final folder = r.parametersSummary.where((x) => x.name == 'cwd' && x.valuePreview.isNotEmpty).firstOrNull;
      return folder == null ? p.valuePreview : '${p.valuePreview}\n\nin ${folder.valuePreview}';
    }
  }
  return null;
}

/// "High risk", "Critical risk"...
String riskLabel(ConfirmationRisk risk) => switch (risk) {
  ConfirmationRisk.low => 'Low risk',
  ConfirmationRisk.medium => 'Medium risk',
  ConfirmationRisk.high => 'High risk',
  ConfirmationRisk.critical => 'Critical risk',
};

/// The tile icon of an approval.
PaiGlyph approvalGlyph(String capability) {
  final family = capability.split('.').first;
  return switch (family) {
    'shell' || 'process' || 'docker' => PaiGlyphs.terminal,
    'files' || 'document' => capability.endsWith('delete') ? PaiGlyphs.trash : PaiGlyphs.file,
    'transfer' => PaiGlyphs.transfers,
    'camera' || 'image' => PaiGlyphs.camera,
    'audio' => PaiGlyphs.mic,
    'screen' || 'computer' || 'input' => PaiGlyphs.laptop,
    'web' => PaiGlyphs.search,
    _ => PaiGlyphs.shield,
  };
}

/// The colour of a risk (tile, label).
Color riskColor(BuildContext context, ConfirmationRisk risk) => switch (risk) {
  ConfirmationRisk.critical || ConfirmationRisk.high => const Color(0xFFB91C1C),
  ConfirmationRisk.medium => const Color(0xFFB45309),
  ConfirmationRisk.low => PaiTileColors.grey,
};

/// What an answer to the question for everything a script reads means.
const String readingNote = 'Only to read, and only for this request. PAI cannot change anything there.';

/// Why the decision has to be made here ("…asks every time and only for this exact command").
String? approvalNote(ConfirmationRequest r) {
  if (r.places.isNotEmpty) return readingNote;
  if (r.untrustedInputs.isNotEmpty) return null; // the warning box says it
  if (r.capability == 'shell.exec') {
    return 'Shell commands can change or delete anything you can, so PAI asks every time and only for this exact '
        'command.';
  }
  if (r.allowsOnly && r.risk.isElevated) return 'This can change or expose data, so PAI asks every time.';
  return null;
}

/// The mark for an action that a condition on something PAI read let through (`CONDITION` in `pai.planning.taint`).
const String _condition = 'condition';

/// The warning when part of the request came from content PAI read, or when that content decided that it runs.
String untrustedWarning(ConfirmationRequest r) {
  final what = r.capability == 'shell.exec' ? 'command' : 'request';
  const source = 'something PAI read (a web page, a file or a message)';
  if (r.untrustedInputs.every((name) => name == _condition) && r.untrustedInputs.isNotEmpty) {
    return 'This $what runs because of $source.';
  }
  return 'Part of this $what came from $source.';
}
