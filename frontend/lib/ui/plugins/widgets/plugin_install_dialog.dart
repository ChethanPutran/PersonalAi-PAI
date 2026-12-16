import 'package:flutter/material.dart';

import '../../../plugins/models/plugin_info.dart';
import '../../../plugins/plugin_settings.dart';
import '../../theme/theme.dart';
import '../../widgets/pai/pai.dart';
import '../plugins_screen.dart' show pluginTile;
import 'plugin_settings_form.dart';

/// Shown BEFORE installing a plugin that declares settings: the user picks them, then the install starts
/// with them. [onInstall] gets only what the user changed from the defaults (an empty map = defaults) and does
/// the install; it must show its own errors, except [PluginSettingsException] (the server refused a value):
/// that keeps the dialog open with the message under the field. Returns true once the install call returned,
/// null when the user cancelled. [plugin] (its version, language and capabilities) fills the quiet look's header and
/// "What it can do" (board PluginInstall); without it those parts are left out.
Future<bool?> showPluginInstallDialog(
  BuildContext context, {
  required String pluginName,
  required String targetName,
  required bool isThisDevice,
  required PluginSettings settings,
  required Future<void> Function(Map<String, dynamic> config) onInstall,
  Widget? footer,
  PluginInfo? plugin,
}) {
  Widget dialog(BuildContext _) => _InstallDialog(
    pluginName: pluginName,
    targetName: targetName,
    isThisDevice: isThisDevice,
    settings: settings,
    onInstall: onInstall,
    footer: footer,
    plugin: plugin,
  );
  if (!context.design.brackets) return showPaiDialog<bool>(context, dismissible: false, maxWidth: 500, builder: dialog);
  return showDialog<bool>(
    context: context,
    barrierDismissible: false,
    builder: (_) => _InstallDialog(
      pluginName: pluginName,
      targetName: targetName,
      isThisDevice: isThisDevice,
      settings: settings,
      onInstall: onInstall,
      footer: footer,
      plugin: plugin,
    ),
  );
}

class _InstallDialog extends StatefulWidget {
  final String pluginName;
  final String targetName;
  final bool isThisDevice;
  final PluginSettings settings;
  final Future<void> Function(Map<String, dynamic> config) onInstall;
  final Widget? footer;
  final PluginInfo? plugin;
  const _InstallDialog({
    required this.pluginName,
    required this.targetName,
    required this.isThisDevice,
    required this.settings,
    required this.onInstall,
    this.footer,
    this.plugin,
  });

  @override
  State<_InstallDialog> createState() => _InstallDialogState();
}

class _InstallDialogState extends State<_InstallDialog> {
  late Map<String, dynamic> _current = Map<String, dynamic>.from(widget.settings.effective);
  Map<String, String> _errors = {};
  String? _message;
  bool _busy = false;

  Future<void> _install() async {
    setState(() {
      _busy = true;
      _errors = {};
      _message = null;
    });
    try {
      await widget.onInstall(settingsChanges(widget.settings, widget.settings.effective, _current));
      if (mounted) Navigator.of(context).pop(true);
    } on PluginSettingsException catch (e) {
      if (!mounted) return;
      setState(() {
        _busy = false;
        _errors = e.fieldErrors;
        _message = e.message;
      });
    }
  }

  String get _lead => widget.isThisDevice
      ? 'Choose how this plugin may work on this device. You can change this later in the plugin settings.'
      : 'Choose how this plugin may work on ${widget.targetName}. You can change this later in the plugin settings.';

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _quiet(context);
    final scheme = Theme.of(context).colorScheme;
    return AlertDialog(
      key: const Key('plugin-install-dialog'),
      title: Text('Install ${widget.pluginName}'),
      content: SizedBox(
        width: 480,
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(_lead, style: Theme.of(context).textTheme.bodySmall),
              const SizedBox(height: PaiSpacing.md),
              PluginSettingsForm(
                settings: widget.settings,
                initial: widget.settings.effective,
                errors: _errors,
                enabled: !_busy,
                onChanged: (v) => _current = v,
              ),
              if (widget.footer != null) widget.footer!,
              if (_message != null)
                Padding(
                  padding: const EdgeInsets.only(top: PaiSpacing.sm),
                  child: Text(
                    _message!,
                    key: const Key('install-dialog-message'),
                    style: TextStyle(color: scheme.error),
                  ),
                ),
            ],
          ),
        ),
      ),
      actions: [
        TextButton(
          key: const Key('install-dialog-cancel'),
          onPressed: _busy ? null : () => Navigator.of(context).pop(),
          child: const Text('Cancel'),
        ),
        FilledButton(
          key: const Key('install-dialog-install'),
          onPressed: _busy ? null : _install,
          child: Text(_busy ? 'Installing…' : 'Install'),
        ),
      ],
    );
  }

  /// Board PluginInstall / PhonePluginInstall: the plugin's tile and version, "Install NAME", what it may use
  /// (the settings form), what it can do, then Cancel / Install (stacked on a phone).
  Widget _quiet(BuildContext context) {
    final pai = context.pai;
    final phone = paiIsPhone(context);
    final p = widget.plugin;
    final (glyph, color) = pluginTile(p?.id ?? widget.pluginName);
    final where = widget.isThisDevice ? (phone ? 'on this phone' : 'on this device') : 'on ${widget.targetName}';
    final versionLine = [
      if (p != null) '${widget.pluginName} ${p.version}',
      if (p != null && p.type != PluginLanguage.unknown) _languageName(p.type),
    ].join(' · ');
    final caps = p?.capabilities ?? const <String>[];
    final title = Text(
      'Install ${widget.pluginName}',
      textAlign: phone ? TextAlign.center : TextAlign.start,
      style: TextStyle(fontSize: phone ? 22 : 20, fontWeight: FontWeight.w700, color: pai.strong),
    );
    return PaiDialogBody(
      key: const Key('plugin-install-dialog'),
      primary: PaiDialogAction(
        _busy ? 'Installing…' : 'Install',
        _busy ? null : _install,
        key: const Key('install-dialog-install'),
      ),
      secondary: PaiDialogAction(
        'Cancel',
        _busy ? null : () => Navigator.of(context).pop(),
        key: const Key('install-dialog-cancel'),
      ),
      children: [
        if (phone) ...[
          Center(child: PaiTile(glyph, color: color, size: 56)),
          const SizedBox(height: 12),
          SizedBox(width: double.infinity, child: title),
          const SizedBox(height: 6),
          SizedBox(
            width: double.infinity,
            child: Text(
              [if (versionLine.isNotEmpty) versionLine, where].join(' · '),
              textAlign: TextAlign.center,
              style: TextStyle(fontSize: 14, color: pai.muted),
            ),
          ),
        ] else ...[
          Row(
            children: [
              PaiTile(glyph, color: color, size: 40),
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    if (versionLine.isNotEmpty) Text(versionLine, style: TextStyle(fontSize: 13, color: pai.muted)),
                    Text.rich(
                      TextSpan(
                        children: [
                          const TextSpan(text: 'On '),
                          TextSpan(
                            text: widget.isThisDevice ? 'this device' : widget.targetName,
                            style: TextStyle(fontWeight: FontWeight.w600, color: pai.strong),
                          ),
                        ],
                      ),
                      style: TextStyle(fontSize: 13, color: pai.muted),
                    ),
                  ],
                ),
              ),
            ],
          ),
          const SizedBox(height: 12),
          title,
        ],
        const SizedBox(height: 12),
        Text(_lead, style: TextStyle(fontSize: 14, height: 1.45, color: pai.muted)),
        const SizedBox(height: 16),
        PluginSettingsForm(
          settings: widget.settings,
          initial: widget.settings.effective,
          errors: _errors,
          enabled: !_busy,
          onChanged: (v) => _current = v,
        ),
        if (caps.isNotEmpty && !phone) ...[
          Text(
            'What it can do',
            style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: pai.muted),
          ),
          const SizedBox(height: 8),
          Wrap(
            spacing: 6,
            runSpacing: 6,
            children: [
              for (final c in caps.take(5)) _chip(context, c),
              if (caps.length > 5) _chip(context, '+ ${caps.length - 5} more'),
            ],
          ),
          const SizedBox(height: 8),
          Text('Changes and deletes still ask you every time.', style: TextStyle(fontSize: 12.5, color: pai.muted)),
        ],
        if (widget.footer != null) widget.footer!,
        if (_message != null)
          Padding(
            padding: const EdgeInsets.only(top: 10),
            child: Text(
              _message!,
              key: const Key('install-dialog-message'),
              style: TextStyle(fontSize: 13, color: pai.red),
            ),
          ),
      ],
    );
  }

  Widget _chip(BuildContext context, String label) => Container(
    padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 4),
    decoration: BoxDecoration(color: context.design.field, borderRadius: BorderRadius.circular(7)),
    child: Text(
      label,
      style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600, color: context.pai.muted),
    ),
  );
}

String _languageName(PluginLanguage l) => switch (l) {
  PluginLanguage.native => 'Native',
  PluginLanguage.kotlin => 'Kotlin',
  PluginLanguage.swift => 'Swift',
  PluginLanguage.python => 'Python',
  PluginLanguage.javascript => 'JavaScript',
  PluginLanguage.unknown => '',
};
