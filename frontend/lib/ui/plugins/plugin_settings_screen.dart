import 'package:flutter/material.dart';

import '../../plugins/plugin_settings.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';
import 'plugins_screen.dart' show pluginTile;
import 'widgets/plugin_settings_form.dart';

/// A plugin's settings on ONE device (this one or another the user owns), built from its `configSchema`.
///
/// [load] and [save] talk to the server (`GET` / `PUT /plugins/device/{device}/{plugin}/config`); they are
/// injected so the screen runs without a network in tests. Changing another device's settings needs that
/// device's "Allow remote plugin install" switch: the server's refusal is shown in plain words.
class PluginSettingsScreen extends StatefulWidget {
  final String pluginName;
  final String deviceName;
  final bool isThisDevice;
  final Future<PluginSettings> Function() load;

  /// Receives only the changed keys (a key back at its default is `null`, the server's "reset").
  final Future<PluginSettings> Function(Map<String, dynamic> changes) save;

  /// Extra content under the form (for example the Android "All files access" notice).
  final Widget? footer;

  /// The quiet look's header: the plugin's tile (by id), what it does and its version on that device.
  final String? pluginId;
  final String description;
  final String? version;

  const PluginSettingsScreen({
    super.key,
    required this.pluginName,
    required this.deviceName,
    required this.isThisDevice,
    required this.load,
    required this.save,
    this.footer,
    this.pluginId,
    this.description = '',
    this.version,
  });

  @override
  State<PluginSettingsScreen> createState() => _PluginSettingsScreenState();
}

class _PluginSettingsScreenState extends State<PluginSettingsScreen> {
  PluginSettings? _settings;
  Map<String, dynamic> _base = {};
  Map<String, dynamic> _current = {};
  int _formGeneration = 0;
  bool _loading = true;
  bool _saving = false;
  String? _loadError;
  String? _message;
  bool _messageIsError = false;
  bool _remoteOff = false;
  Map<String, String> _fieldErrors = {};

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    setState(() {
      _loading = true;
      _loadError = null;
    });
    try {
      final s = await widget.load();
      if (!mounted) return;
      setState(() {
        _settings = s;
        _base = Map<String, dynamic>.from(s.effective);
        _current = Map<String, dynamic>.from(s.effective);
        _formGeneration++;
        _loading = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _loadError = e is PluginSettingsException ? e.message : "Couldn't load the settings.";
        _loading = false;
      });
    }
  }

  Map<String, dynamic> get _changes => _settings == null ? const {} : settingsChanges(_settings!, _base, _current);

  Future<void> _save() async {
    final changes = _changes;
    if (changes.isEmpty) return;
    setState(() {
      _saving = true;
      _message = null;
      _fieldErrors = {};
      _remoteOff = false;
    });
    try {
      final s = await widget.save(changes);
      if (!mounted) return;
      setState(() {
        _settings = s;
        _base = Map<String, dynamic>.from(s.effective);
        _current = Map<String, dynamic>.from(s.effective);
        _formGeneration++;
        _saving = false;
        _messageIsError = false;
        _message = widget.isThisDevice ? 'Saved.' : 'Saved. ${widget.deviceName} applies it as soon as it is online.';
      });
    } on PluginSettingsException catch (e) {
      if (!mounted) return;
      setState(() {
        _saving = false;
        _messageIsError = true;
        _message = e.message;
        _fieldErrors = e.fieldErrors;
        _remoteOff = e.remoteOff;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _saving = false;
        _messageIsError = true;
        _message = "Couldn't save the settings.";
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _quiet(context);
    return HudScaffold(
      appBar: HudAppBar(
        title: '${widget.pluginName} settings',
        actions: [
          IconButton(icon: const Icon(Icons.refresh), tooltip: 'Reload', onPressed: _loading || _saving ? null : _load),
        ],
      ),
      body: _body(context),
    );
  }

  Widget _body(BuildContext context) {
    if (_loading) return const Center(child: CircularProgressIndicator());
    if (_loadError != null) {
      return HudErrorState(title: "Couldn't load settings", details: _loadError, onRetry: _load);
    }
    final s = _settings!;
    if (!s.hasSettings) {
      return const HudEmptyState(
        icon: Icons.tune,
        title: 'No settings',
        message: 'This plugin has nothing to configure.',
      );
    }
    final scheme = Theme.of(context).colorScheme;
    final text = Theme.of(context).textTheme;
    final changed = _changes.isNotEmpty;
    return Align(
      alignment: Alignment.topCenter,
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 860),
        child: ListView(
          padding: const EdgeInsets.all(PaiSpacing.lg),
          children: [
            Text(
              widget.isThisDevice ? 'On this device' : 'On ${widget.deviceName}',
              key: const Key('settings-target'),
              style: context.pai.mono(size: 12),
            ),
            const SizedBox(height: PaiSpacing.md),
            PluginSettingsForm(
              key: ValueKey('form-$_formGeneration'),
              settings: s,
              initial: _current,
              errors: _fieldErrors,
              enabled: !_saving,
              onChanged: (v) => setState(() {
                _current = v;
                _message = null;
                _fieldErrors = {};
              }),
            ),
            if (widget.footer != null) ...[
              KeyedSubtree(key: ValueKey('footer-$_formGeneration'), child: widget.footer!),
              const SizedBox(height: PaiSpacing.lg),
            ],
            if (_message != null)
              Padding(
                padding: const EdgeInsets.only(bottom: PaiSpacing.md),
                child: Row(
                  key: const Key('settings-message'),
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Icon(
                      _messageIsError ? Icons.error_outline : Icons.check_circle_outline,
                      size: 18,
                      color: _messageIsError ? scheme.error : scheme.primary,
                    ),
                    const SizedBox(width: 6),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            _message!,
                            style: text.bodyMedium?.copyWith(color: _messageIsError ? scheme.error : scheme.primary),
                          ),
                          if (_remoteOff)
                            Text(
                              'Open Profile on ${widget.deviceName} and turn on "Allow remote plugin install", then try again.',
                              key: const Key('settings-remote-hint'),
                              style: text.bodySmall,
                            ),
                        ],
                      ),
                    ),
                  ],
                ),
              ),
            GlowButton(
              key: const Key('settings-save'),
              label: _saving ? 'Saving…' : 'Save settings',
              icon: Icons.check,
              expanded: true,
              loading: _saving,
              onPressed: changed && !_saving ? _save : null,
            ),
          ],
        ),
      ),
    );
  }

  // ------------------------------------------------------------ quiet look (boards PluginSettings, PhonePluginSettings)

  Widget _quiet(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    final canPop = Navigator.of(context).canPop();
    final changed = _changes.isNotEmpty;
    final target = widget.isThisDevice ? 'this device' : widget.deviceName;
    final save = PaiPillButton(
      key: const Key('settings-save'),
      label: _saving ? 'Saving…' : 'Save settings',
      radius: phone ? 12 : 8,
      height: phone ? 48 : 30,
      expand: phone,
      onPressed: changed && !_saving ? _save : null,
    );
    final (glyph, color) = pluginTile(widget.pluginId ?? widget.pluginName);

    Widget back() => Semantics(
      button: true,
      label: 'Back to Capabilities',
      excludeSemantics: true,
      child: InkWell(
        key: const Key('settings-back'),
        borderRadius: BorderRadius.circular(8),
        onTap: () => Navigator.of(context).maybePop(),
        child: SizedBox(
          height: phone ? 44 : 30,
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              PaiIcon(PaiGlyphs.chevronLeft, size: phone ? 22 : 15, color: d.accentText, strokeWidth: phone ? 2.2 : 2),
              const SizedBox(width: 2),
              Text(
                'Capabilities',
                style: TextStyle(fontSize: phone ? 16 : 13, fontWeight: FontWeight.w500, color: d.accentText),
              ),
            ],
          ),
        ),
      ),
    );

    final targetPill = Container(
      key: const Key('settings-target'),
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
      decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(8)),
      child: Text(
        widget.isThisDevice ? 'On this device' : 'On ${widget.deviceName}',
        style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: p.strong),
      ),
    );

    final Widget content;
    if (_loading) {
      content = const Center(child: CircularProgressIndicator(strokeWidth: 2));
    } else if (_loadError != null) {
      content = Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Text(
                "Couldn't load the settings",
                style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
              ),
              const SizedBox(height: 6),
              Text(
                _loadError!,
                textAlign: TextAlign.center,
                style: TextStyle(fontSize: 13, color: p.muted),
              ),
              const SizedBox(height: 14),
              PaiPillButton(label: 'Try again', onPressed: _load),
            ],
          ),
        ),
      );
    } else if (!_settings!.hasSettings) {
      content = Center(
        child: Text('This plugin has nothing to configure.', style: TextStyle(fontSize: 13.5, color: p.muted)),
      );
    } else {
      final head = phone
          ? Row(
              children: [
                PaiTile(glyph, color: color, size: 52),
                const SizedBox(width: 14),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        '${widget.pluginName} settings',
                        key: const Key('settings-title'),
                        style: TextStyle(fontSize: 24, fontWeight: FontWeight.w800, color: p.strong, height: 1.15),
                      ),
                      const SizedBox(height: 3),
                      Text(
                        [
                          widget.isThisDevice ? 'This device' : widget.deviceName,
                          if (widget.version != null) 'version ${widget.version}',
                        ].join(' · '),
                        style: TextStyle(fontSize: 14, color: p.muted),
                      ),
                    ],
                  ),
                ),
              ],
            )
          : Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                PaiTile(glyph, color: color, size: 48),
                const SizedBox(width: 14),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        widget.pluginName,
                        key: const Key('settings-title'),
                        style: TextStyle(fontSize: 20, fontWeight: FontWeight.w700, color: p.strong),
                      ),
                      if (widget.description.isNotEmpty)
                        Padding(
                          padding: const EdgeInsets.only(top: 3),
                          child: Text(widget.description, style: TextStyle(fontSize: 13, color: p.muted)),
                        ),
                    ],
                  ),
                ),
                const SizedBox(width: 12),
                targetPill,
              ],
            );
      content = ListView(
        key: const Key('settings-list'),
        padding: EdgeInsets.fromLTRB(20, phone ? 6 : 28, 20, 28),
        children: [
          Center(
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 720),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  head,
                  const SizedBox(height: 24),
                  PluginSettingsForm(
                    key: ValueKey('form-$_formGeneration'),
                    settings: _settings!,
                    initial: _current,
                    errors: _fieldErrors,
                    enabled: !_saving,
                    onChanged: (v) => setState(() {
                      _current = v;
                      _message = null;
                      _fieldErrors = {};
                    }),
                  ),
                  if (widget.footer != null) ...[
                    KeyedSubtree(key: ValueKey('footer-$_formGeneration'), child: widget.footer!),
                    const SizedBox(height: 20),
                  ],
                  if (_message != null)
                    Padding(
                      key: const Key('settings-message'),
                      padding: const EdgeInsets.fromLTRB(4, 0, 4, 14),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(_message!, style: TextStyle(fontSize: 13.5, color: _messageIsError ? p.red : p.green)),
                          if (_remoteOff)
                            Padding(
                              padding: const EdgeInsets.only(top: 3),
                              child: Text(
                                'Open Profile on ${widget.deviceName} and turn on "Allow remote plugin install", '
                                'then try again.',
                                key: const Key('settings-remote-hint'),
                                style: TextStyle(fontSize: 12.5, color: p.muted),
                              ),
                            ),
                        ],
                      ),
                    ),
                  if (phone) ...[
                    save,
                    if (!widget.isThisDevice)
                      Padding(
                        padding: const EdgeInsets.only(top: 10),
                        child: Text(
                          'Saved settings go to $target the next time it connects.',
                          textAlign: TextAlign.center,
                          style: TextStyle(fontSize: 13, color: p.muted),
                        ),
                      ),
                  ],
                ],
              ),
            ),
          ),
        ],
      );
    }

    return Scaffold(
      backgroundColor: phone ? d.grouped : d.base,
      body: SafeArea(
        bottom: false,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            if (phone)
              Padding(
                padding: const EdgeInsets.only(left: 14),
                child: Align(alignment: Alignment.centerLeft, child: canPop ? back() : const SizedBox(height: 44)),
              )
            else
              Container(
                height: 52,
                padding: const EdgeInsets.symmetric(horizontal: 20),
                decoration: BoxDecoration(
                  border: Border(bottom: BorderSide(color: d.hairline)),
                ),
                child: Row(
                  children: [
                    if (canPop) ...[back(), const SizedBox(width: 14)],
                    Expanded(
                      child: Text(
                        '${widget.pluginName} settings',
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
                      ),
                    ),
                    if (_settings?.hasSettings ?? false) save,
                  ],
                ),
              ),
            Expanded(child: content),
          ],
        ),
      ),
    );
  }
}
