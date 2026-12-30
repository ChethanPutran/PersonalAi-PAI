import 'package:flutter/material.dart';

import '../../services/voice/device/speech_models.dart';
import '../../services/voice/voice_events.dart' show SpeechPlace;
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';

/// "Where PAI listens": the server (the default) or this device, and the speech models of this device: the ones here
/// (used without downloading again) and the ones that can be downloaded. Drawn from widgets that follow the app's look.
class SpeechPlacePicker extends StatefulWidget {
  final SpeechModels models;

  /// The choice in effect changed (a running call follows it).
  final VoidCallback? onChanged;
  const SpeechPlacePicker({super.key, required this.models, this.onChanged});

  @override
  State<SpeechPlacePicker> createState() => _SpeechPlacePickerState();
}

class _SpeechPlacePickerState extends State<SpeechPlacePicker> {
  SpeechModels get _m => widget.models;

  /// "This device" was tapped but no model is chosen yet, so the server still listens.
  bool _picking = false;

  @override
  void initState() {
    super.initState();
    if (_m.supported) _m.refresh();
  }

  Future<void> _place(SpeechPlace place) async {
    final chosen = _m.choice.model;
    final ready = chosen != null && _m.installedIds.contains(chosen.id);
    setState(() => _picking = place == SpeechPlace.device && !ready);
    if (_picking) return;
    await _m.setPlace(place);
    widget.onChanged?.call();
  }

  Future<void> _use(SpeechModel model) async {
    if (!await _m.use(model)) return;
    if (mounted) setState(() => _picking = false);
    widget.onChanged?.call();
  }

  Future<void> _delete(SpeechModel model) async {
    final inUse = _m.choice.place == SpeechPlace.device && _m.choice.model?.id == model.id;
    await _m.delete(model);
    if (inUse) widget.onChanged?.call();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(listenable: _m, builder: (context, _) => _body(context));

  Widget _body(BuildContext context) {
    if (!_m.supported) {
      return const PaiNote("PAI's server listens. This device cannot do it itself.", key: Key('speech-unsupported'));
    }
    final onDevice = _picking || _m.choice.place == SpeechPlace.device;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        const PaiGroupLabel('Where PAI listens'),
        PaiSegments<SpeechPlace>(
          key: const Key('speech-place'),
          expand: true,
          items: const [
            (SpeechPlace.server, 'Server', Key('speech-server')),
            (SpeechPlace.device, 'This device', Key('speech-device')),
          ],
          value: onDevice ? SpeechPlace.device : SpeechPlace.server,
          onChanged: _place,
        ),
        PaiFootnote(
          !onDevice
              ? "Your voice is sent to your PAI server and turned into text there."
              : _picking
              ? 'Choose a model below. Until one is ready, the server listens.'
              : 'Your voice stays on this device; only the text is sent.',
        ),
        if (onDevice) ..._lists(context),
      ],
    );
  }

  List<Widget> _lists(BuildContext context) => [
    const SizedBox(height: 14),
    if (_m.error != null) ...[
      PaiNote(
        _m.error!,
        key: const Key('speech-error'),
        tone: PaiNoteTone.bad,
        action: _m.all.length > 1 ? null : PaiFormButton('Retry', onPressed: _m.refresh),
      ),
      const SizedBox(height: 14),
    ],
    if (_m.loading && _m.all.isEmpty) const LinearProgressIndicator(minHeight: 2),
    if (_m.onDevice.isNotEmpty) ...[
      const PaiGroupLabel('On this device'),
      PaiGroup(dividerIndent: 14, children: [for (final m in _m.onDevice) _installedRow(context, m)]),
      const SizedBox(height: 14),
    ],
    if (_m.downloadable.isNotEmpty) ...[
      const PaiGroupLabel('Can be downloaded'),
      PaiGroup(dividerIndent: 14, children: [for (final m in _m.downloadable) _downloadRow(m)]),
      const PaiFootnote('Smaller models answer faster on a modest device; larger ones make fewer mistakes.'),
    ],
  ];

  static String _size(SpeechModel m) => '${(m.bytes / 1e6).round()} MB';

  Widget _installedRow(BuildContext context, SpeechModel m) {
    final used = m.id == _m.choice.model?.id && _m.choice.place == SpeechPlace.device;
    return PaiRow(
      key: Key('speech-model-${m.id}'),
      title: m.label,
      subtitle: used ? 'In use · ${_size(m)}' : _size(m),
      subtitleColor: used ? context.design.accentText : null,
      selected: used,
      chevron: false,
      onTap: used ? null : () => _use(m),
      trailing: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          if (!used) PaiFormButton('Use', key: Key('speech-use-${m.id}'), onPressed: () => _use(m)),
          PaiFormButton(
            'Delete',
            key: Key('speech-delete-${m.id}'),
            link: true,
            danger: true,
            onPressed: () => _delete(m),
          ),
        ],
      ),
    );
  }

  Widget _downloadRow(SpeechModel m) {
    final running = _m.downloadingId == m.id;
    return PaiRow(
      key: Key('speech-model-${m.id}'),
      title: m.label,
      subtitle: running ? '${(_m.progress * 100).round()}% of ${_size(m)}' : _size(m),
      chevron: false,
      trailing: running
          ? PaiFormButton('Stop', key: const Key('speech-stop'), onPressed: _m.cancelDownload)
          : PaiFormButton(
              'Download',
              key: Key('speech-download-${m.id}'),
              onPressed: _m.downloadingId == null ? () => _use(m) : null,
            ),
    );
  }
}
