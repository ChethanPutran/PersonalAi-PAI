import 'package:flutter/material.dart';

import 'dart:ui' show ImageFilter;

import '../../agents/agent_service.dart';
import '../../core/api/api_client.dart';
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';

part 'start_agent_quiet.dart';

/// The "new agent" form: a goal, and either "choose the tools for me" (the server picks the ones that fit the
/// goal) or "I'll pick" (a checklist grouped by plugin). Returns the started agent, or null if cancelled.
Future<AgentRunInfo?> showStartAgentSheet(BuildContext context, {required AgentService service, String? deviceId}) {
  if (!context.design.brackets) return _showQuietStartAgent(context, service: service, deviceId: deviceId);
  return showModalBottomSheet<AgentRunInfo>(
    useRootNavigator: true,
    context: context,
    isScrollControlled: true,
    showDragHandle: true,
    builder: (_) => StartAgentSheet(service: service, deviceId: deviceId),
  );
}

class StartAgentSheet extends StatefulWidget {
  const StartAgentSheet({super.key, required this.service, this.deviceId});
  final AgentService service;
  final String? deviceId;

  @override
  State<StartAgentSheet> createState() => _StartAgentSheetState();
}

class _StartAgentSheetState extends State<StartAgentSheet> {
  final _goal = TextEditingController();
  bool _auto = true;
  List<AgentToolInfo>? _tools; // loaded when the user chooses "I'll pick"
  final Set<String> _picked = {};
  List<String>? _preview; // what "choose for me" would give
  bool _busy = false;
  String? _error;

  @override
  void dispose() {
    _goal.dispose();
    super.dispose();
  }

  bool get _canStart => !_busy && _goal.text.trim().isNotEmpty && (_auto || _picked.isNotEmpty);

  String _plain(Object e) {
    if (e is ApiException) {
      final b = e.body;
      final detail = b is Map ? b['detail'] : null;
      if (e.statusCode == 403 && detail is Map && detail['code'] == 'agent_plugin_disabled') {
        return 'Agents are switched off. Turn on the Agent plugin in Plugins first.';
      }
      if (detail is Map && detail['message'] != null) return detail['message'].toString();
      if (detail is String) return detail;
      return 'The server refused (${e.statusCode}).';
    }
    return 'Could not reach the server.';
  }

  Future<void> _loadTools() async {
    try {
      final t = await widget.service.availableTools();
      if (mounted) setState(() => _tools = t);
    } catch (e) {
      if (mounted) setState(() => _error = _plain(e));
    }
  }

  Future<void> _previewAuto() async {
    if (_goal.text.trim().isEmpty) return;
    try {
      final p = await widget.service.suggestTools(_goal.text.trim());
      if (mounted) setState(() => _preview = p);
    } catch (e) {
      if (mounted) setState(() => _error = _plain(e));
    }
  }

  Future<void> _start() async {
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      final tools = _auto ? const <String>[] : (_picked.toList()..sort());
      final a = await widget.service.start(goal: _goal.text.trim(), tools: tools, deviceId: widget.deviceId);
      if (mounted) Navigator.of(context).pop(a);
    } catch (e) {
      if (mounted) setState(() => _error = _plain(e));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  void _set(VoidCallback change) => setState(change);

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _quietBuild(context);
    final text = Theme.of(context).textTheme;
    final families = <String, List<AgentToolInfo>>{};
    for (final t in _tools ?? const <AgentToolInfo>[]) {
      families.putIfAbsent(t.family, () => []).add(t);
    }
    return Padding(
      padding: EdgeInsets.only(bottom: MediaQuery.of(context).viewInsets.bottom),
      child: SingleChildScrollView(
        padding: const EdgeInsets.fromLTRB(PaiSpacing.lg, 0, PaiSpacing.lg, PaiSpacing.lg),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          mainAxisSize: MainAxisSize.min,
          children: [
            Text('New agent', style: text.titleLarge),
            const SizedBox(height: PaiSpacing.md),
            TextField(
              key: const Key('agent-goal'),
              controller: _goal,
              minLines: 2,
              maxLines: 5,
              maxLength: 4000,
              textInputAction: TextInputAction.newline,
              decoration: const InputDecoration(
                labelText: 'What should it do?',
                hintText: 'e.g. Open Settings and find the Google account section',
                border: OutlineInputBorder(),
              ),
              onChanged: (_) => setState(() => _preview = null),
            ),
            const SizedBox(height: PaiSpacing.sm),
            Text('Tools it may use', style: text.labelLarge),
            const SizedBox(height: PaiSpacing.xs),
            SegmentedButton<bool>(
              key: const Key('tools-mode'),
              showSelectedIcon: false,
              segments: const [
                ButtonSegment(value: true, label: Text('Choose for me')),
                ButtonSegment(value: false, label: Text("I'll pick")),
              ],
              selected: {_auto},
              onSelectionChanged: (s) {
                setState(() => _auto = s.first);
                if (!_auto && _tools == null) _loadTools();
              },
            ),
            const SizedBox(height: PaiSpacing.sm),
            if (_auto) ...[
              Text(
                'The server picks the tools that fit your goal. It can only use what you already have, and never '
                'other agents.',
                style: text.bodySmall?.copyWith(color: context.pai.muted),
              ),
              TextButton.icon(
                onPressed: _goal.text.trim().isEmpty ? null : _previewAuto,
                icon: const Icon(Icons.visibility_outlined, size: 18),
                label: const Text('Preview the tools'),
              ),
              if (_preview != null)
                Wrap(spacing: 6, runSpacing: 4, children: [for (final t in _preview!) Chip(label: Text(t))]),
            ] else if (_tools == null)
              const Padding(
                padding: EdgeInsets.all(PaiSpacing.md),
                child: Center(child: CircularProgressIndicator()),
              )
            else
              for (final e in families.entries)
                ExpansionTile(
                  key: Key('family-${e.key}'),
                  tilePadding: EdgeInsets.zero,
                  title: Text('${e.key}  (${e.value.where((t) => _picked.contains(t.id)).length}/${e.value.length})'),
                  children: [
                    for (final t in e.value)
                      CheckboxListTile(
                        key: Key('tool-${t.id}'),
                        dense: true,
                        contentPadding: EdgeInsets.zero,
                        controlAffinity: ListTileControlAffinity.leading,
                        title: Text(t.id),
                        subtitle: t.description.isEmpty
                            ? null
                            : Text(t.description, maxLines: 2, overflow: TextOverflow.ellipsis),
                        value: _picked.contains(t.id),
                        onChanged: (v) => setState(() => v == true ? _picked.add(t.id) : _picked.remove(t.id)),
                      ),
                  ],
                ),
            if (_error != null)
              Padding(
                padding: const EdgeInsets.only(top: PaiSpacing.sm),
                child: Text(
                  _error!,
                  key: const Key('start-error'),
                  style: TextStyle(color: Theme.of(context).colorScheme.error),
                ),
              ),
            const SizedBox(height: PaiSpacing.md),
            SizedBox(
              width: double.infinity,
              child: FilledButton.icon(
                key: const Key('start-agent'),
                onPressed: _canStart ? _start : null,
                icon: _busy
                    ? const SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2))
                    : const Icon(Icons.play_arrow),
                label: const Text('Start agent'),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
