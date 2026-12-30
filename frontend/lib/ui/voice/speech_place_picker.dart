import 'package:flutter/material.dart';

import '../../core/api/api_client.dart';
import '../../services/voice/device/speech_models.dart';
import '../../services/voice/server_voices.dart';
import '../../services/voice/voice_events.dart' show SpeechPlace;
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';

/// Settings > Speech: where PAI listens and where its voice is made.
class SpeechSettings extends StatelessWidget {
  final ApiClient api;
  const SpeechSettings({super.key, required this.api});

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      for (final kind in SpeechKind.values)
        Padding(
          padding: EdgeInsets.only(top: kind == SpeechKind.values.first ? 0 : 24),
          child: SpeechPlacePicker(models: SpeechModels.of(api, kind), serverVoices: ServerVoices.of(api)),
        ),
    ],
  );
}

/// The words of one [SpeechKind].
class _Words {
  final String title, unsupported, server, picking, device, advice;
  const _Words({
    required this.title,
    required this.unsupported,
    required this.server,
    required this.picking,
    required this.device,
    required this.advice,
  });

  static const listening = _Words(
    title: 'Where PAI listens',
    unsupported: "PAI's server listens. This device cannot do it itself.",
    server: 'Your voice is sent to your PAI server and turned into text there.',
    picking: 'Choose a model below. Until one is ready, the server listens.',
    device: 'Your voice stays on this device; only the text is sent.',
    advice: 'Smaller models answer faster on a modest device; larger ones make fewer mistakes.',
  );
  static const speaking = _Words(
    title: 'Where PAI speaks',
    unsupported: "PAI's server makes the voice. This device cannot do it itself.",
    server: 'Your PAI server makes the voice and sends the sound.',
    picking: 'Choose a voice below. Until one is ready, the server speaks.',
    device: 'This device makes the voice. A voice speaks one language: choose the one you talk in.',
    advice: 'Piper voices are fast on any device. Kokoro voices sound more natural but need a fast one.',
  );
}

/// The server (the default) or this device, and the speech models or voices of this device: the ones here
/// (used without downloading again) and the ones that can be downloaded. Drawn from widgets that follow the app's look.
class SpeechPlacePicker extends StatefulWidget {
  final SpeechModels models;

  /// The choice in effect changed (a running call follows it).
  final VoidCallback? onChanged;

  /// The server's voices, to choose from while the server speaks. Only used for [SpeechKind.speaking].
  final ServerVoices? serverVoices;

  /// Set during a call: another server voice was picked and is to be used in it.
  final ValueChanged<String>? onServerVoice;
  const SpeechPlacePicker({super.key, required this.models, this.onChanged, this.serverVoices, this.onServerVoice});

  @override
  State<SpeechPlacePicker> createState() => _SpeechPlacePickerState();
}

class _SpeechPlacePickerState extends State<SpeechPlacePicker> {
  SpeechModels get _m => widget.models;

  /// "This device" was tapped but no model is chosen yet, so the server still listens.
  bool _picking = false;

  /// Which language's voices are offered; null = that of the voice in use, else the app's.
  String? _language;

  _Words get _words => switch (_m.kind) {
    SpeechKind.listening => _Words.listening,
    SpeechKind.speaking => _Words.speaking,
  };

  /// Two pickers can be on one page.
  Key _key(String name) => Key(_m.kind == SpeechKind.listening ? 'speech-$name' : 'voice-$name');

  static const _languageNames = {
    'en-us': 'English (US)',
    'en-gb': 'English (UK)',
    'hi-in': 'Hindi',
    'es-mx': 'Spanish',
    'pt-br': 'Portuguese (Brazil)',
  };

  ServerVoices? get _server => _m.kind == SpeechKind.speaking ? widget.serverVoices : null;

  @override
  void initState() {
    super.initState();
    _server?.refresh();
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
  Widget build(BuildContext context) =>
      ListenableBuilder(listenable: Listenable.merge([_m, _server]), builder: (context, _) => _body(context));

  Widget _body(BuildContext context) {
    if (!_m.supported) {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          PaiGroupLabel(_words.title),
          PaiNote(_words.unsupported, key: _key('unsupported')),
          ..._serverVoice(),
        ],
      );
    }
    final onDevice = _picking || _m.choice.place == SpeechPlace.device;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        PaiGroupLabel(_words.title),
        PaiSegments<SpeechPlace>(
          key: _key('place'),
          expand: true,
          items: [(SpeechPlace.server, 'Server', _key('server')), (SpeechPlace.device, 'This device', _key('device'))],
          value: onDevice ? SpeechPlace.device : SpeechPlace.server,
          onChanged: _place,
        ),
        PaiFootnote(
          !onDevice
              ? _words.server
              : _picking
              ? _words.picking
              : _words.device,
        ),
        if (onDevice) ..._lists(context) else ..._serverVoice(),
      ],
    );
  }

  Future<void> _chooseServerVoice(String voice) async {
    if (await _server!.choose(voice)) widget.onServerVoice?.call(voice);
  }

  /// Which of its voices the server speaks with.
  List<Widget> _serverVoice() {
    final v = _server;
    if (v == null || (!v.available && v.note == null)) return const [];
    return [
      const SizedBox(height: 14),
      if (v.canChoose)
        PaiGroup(
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(14, 4, 10, 4),
              child: Row(
                children: [
                  Expanded(
                    child: DropdownButtonHideUnderline(
                      child: DropdownButton<String>(
                        key: const Key('server-voice'),
                        isExpanded: true,
                        value: v.all.any((x) => x.id == v.current) ? v.current : null,
                        items: [
                          for (final x in v.all)
                            DropdownMenuItem(
                              value: x.id,
                              child: Text(
                                x.installed ? x.label : '${x.label} · downloads on first use',
                                overflow: TextOverflow.ellipsis,
                              ),
                            ),
                        ],
                        onChanged: (id) => id == null || id == v.current ? null : _chooseServerVoice(id),
                      ),
                    ),
                  ),
                  if (v.canPlay && widget.onServerVoice == null) ...[
                    const SizedBox(width: 8),
                    PaiFormButton('Listen', key: const Key('server-voice-play'), onPressed: v.playing ? null : v.play),
                  ],
                ],
              ),
            ),
          ],
        ),
      if (v.note != null && v.failed)
        Padding(
          padding: const EdgeInsets.only(top: 10),
          child: PaiNote(v.note!, key: const Key('server-voice-error'), tone: PaiNoteTone.bad),
        )
      else
        PaiFootnote(
          v.note ??
              (!v.canChoose
                  ? 'Your administrator chose the voice for everyone.'
                  : widget.onServerVoice != null
                  ? 'Applies from the next answer.'
                  : 'Applies to your next voice conversation, on all your devices.'),
        ),
    ];
  }

  /// The languages of the voices that can be downloaded, in the catalogue's order.
  List<String> get _languages => {for (final m in _m.all) m.language}.toList();

  String _shownLanguage(BuildContext context) {
    final languages = _languages;
    final app = Localizations.localeOf(context).languageCode;
    return [
      _language,
      _m.choice.model?.language,
      ...languages.where((l) => l.split('-').first == app),
      ...languages,
    ].firstWhere((l) => l != null && languages.contains(l), orElse: () => '')!;
  }

  /// Speech-to-text models are few; there are about fifty voices, so they are offered language by language.
  List<SpeechModel> _offered(BuildContext context) {
    if (_m.kind == SpeechKind.listening) return _m.downloadable;
    final language = _shownLanguage(context);
    return [
      for (final m in _m.downloadable)
        if (m.language == language) m,
    ];
  }

  Widget _languageRow(BuildContext context) => PaiRow(
    title: 'Language',
    chevron: false,
    trailing: DropdownButtonHideUnderline(
      child: DropdownButton<String>(
        key: _key('language'),
        value: _shownLanguage(context),
        items: [for (final l in _languages) DropdownMenuItem(value: l, child: Text(_languageNames[l] ?? l))],
        onChanged: (l) => setState(() => _language = l),
      ),
    ),
  );

  List<Widget> _lists(BuildContext context) => [
    const SizedBox(height: 14),
    if (_m.error != null) ...[
      PaiNote(
        _m.error!,
        key: _key('error'),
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
      PaiGroup(
        dividerIndent: 14,
        children: [
          if (_m.kind == SpeechKind.speaking) _languageRow(context),
          for (final m in _offered(context)) _downloadRow(m),
        ],
      ),
      PaiFootnote(_words.advice),
    ],
  ];

  static String _size(SpeechModel m) => '${(m.bytes / 1e6).round()} MB';

  /// "Bella, female, US English (Kokoro)" as "Bella" with "Female · Kokoro" below: a phone cuts the long form off
  /// before the engine. The language is the section's own choice, except among the voices already here.
  static (String, String) _names(SpeechModel m, {required bool withLanguage}) {
    final parts = RegExp(r'^(.+), (female|male), (.+) \((\w+)\)$').firstMatch(m.label);
    if (parts == null) return (m.label, '');
    final sex = parts[2] == 'female' ? 'Female' : 'Male';
    return (parts[1]!, [sex, if (withLanguage) parts[3]!, parts[4]!].map((s) => '$s · ').join());
  }

  Widget _installedRow(BuildContext context, SpeechModel m) {
    final used = m.id == _m.choice.model?.id && _m.choice.place == SpeechPlace.device;
    final (name, details) = _names(m, withLanguage: true);
    return PaiRow(
      key: _key('model-${m.id}'),
      title: name,
      subtitle: '${used ? 'In use · ' : ''}$details${_size(m)}',
      subtitleColor: used ? context.design.accentText : null,
      selected: used,
      chevron: false,
      onTap: used ? null : () => _use(m),
      trailing: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          if (!used) PaiFormButton('Use', key: _key('use-${m.id}'), onPressed: () => _use(m)),
          PaiFormButton('Delete', key: _key('delete-${m.id}'), link: true, danger: true, onPressed: () => _delete(m)),
        ],
      ),
    );
  }

  Widget _downloadRow(SpeechModel m) {
    final missing = _m.missingBytes[m.id] ?? m.bytes;
    // Voices share most of their files, so a second one is often much smaller than the first.
    final size = missing < 1e6 ? 'under 1 MB' : '${(missing / 1e6).round()} MB';
    final running = _m.downloadingId == m.id;
    final (name, details) = _names(m, withLanguage: false);
    return PaiRow(
      key: _key('model-${m.id}'),
      title: name,
      subtitle: running ? '${(_m.progress * 100).round()}% of $size' : '$details$size',
      chevron: false,
      trailing: running
          ? PaiFormButton('Stop', key: _key('stop'), onPressed: _m.cancelDownload)
          : PaiFormButton(
              'Download',
              key: _key('download-${m.id}'),
              onPressed: _m.downloadingId == null ? () => _use(m) : null,
            ),
    );
  }
}
