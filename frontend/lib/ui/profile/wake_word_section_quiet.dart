part of 'wake_word_section.dart';

// The quiet look of "Wake word" (boards SettingsWakeWord and PhoneSettingsWakeWord, PAI-FE-011): the switch and the
// chosen word in one grouped card, your own requests with their state in a second one, ending with "Ask for my own
// wake word". Loading, saving the choice and sending a request are the HUD section's.

extension _QuietWakeWord on _WakeWordSectionState {
  Widget _quietBuild(BuildContext context) {
    final p = context.pai;
    final phone = paiIsPhone(context);
    if (_loading) {
      return const Padding(padding: EdgeInsets.symmetric(vertical: 16), child: LinearProgressIndicator(minHeight: 2));
    }
    final catalog = _catalog;
    if (_error != null || catalog == null) {
      return PaiNote(
        _error ?? 'Wake words are unavailable.',
        key: const Key('wake-error'),
        tone: PaiNoteTone.bad,
        action: PaiFormButton('Retry', onPressed: _load),
      );
    }
    if (!catalog.enabled) {
      return const PaiNote('Wake words are turned off on this server.', key: Key('wake-off'));
    }
    final words = catalog.words;
    final selected = words.where((w) => w.id == _choice.wordId).firstOrNull;
    final listenHint = phone
        ? null
        : 'Heard on this device only while the app is open; the audio is scored here and never sent or stored.';
    final builtIn = [for (final w in words.where((w) => !w.custom)) w.label];
    final wordHint = builtIn.isEmpty ? null : '${builtIn.join(', ')}, or one your admin added';

    final picker = PopupMenuButton<String>(
      key: const Key('wake-word'),
      tooltip: 'Wake word',
      initialValue: selected?.id,
      onSelected: (id) => _set(_choice.copyWith(wordId: id)),
      itemBuilder: (_) => [
        for (final w in words) PopupMenuItem(value: w.id, child: Text(w.custom ? '${w.label} (yours)' : w.label)),
      ],
      child: phone
          ? Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Text(selected?.label ?? 'Choose', style: TextStyle(fontSize: 16, color: p.muted)),
                const SizedBox(width: 6),
                PaiIcon(PaiGlyphs.chevronRight, size: 14, color: p.faint),
              ],
            )
          : Container(
              height: 28,
              padding: const EdgeInsets.symmetric(horizontal: 10),
              decoration: BoxDecoration(
                color: context.design.raised,
                borderRadius: BorderRadius.circular(7),
                border: Border.all(color: context.design.hairlineStrong),
              ),
              child: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Text(
                    selected?.label ?? 'Choose',
                    style: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: p.strong),
                  ),
                  const SizedBox(width: 6),
                  PaiIcon(PaiGlyphs.chevronDown, size: 12, color: p.muted),
                ],
              ),
            ),
    );

    (String, Color) state(WakeWordRequest r) => switch (r.status) {
      'done' => ('Ready', p.green),
      'rejected' => ('Not possible', p.red),
      _ => ('Waiting', p.amber),
    };
    String detail(WakeWordRequest r) => switch (r.status) {
      'done' => 'Ready: pick it in the list above.${r.note.isEmpty ? '' : ' ${r.note}'}',
      'rejected' => 'Not possible.${r.note.isEmpty ? '' : ' ${r.note}'}',
      _ => 'Waiting for an administrator to train it.',
    };

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        PaiGroup(
          dividerIndent: 14,
          children: [
            PaiRow(
              title: 'Listen for a wake word',
              subtitle: listenHint,
              subtitleLines: 2,
              trailing: PaiSwitch(
                key: const Key('wake-enabled'),
                value: _choice.enabled,
                label: 'Listen for a wake word',
                onChanged: (v) => _set(_choice.copyWith(enabled: v)),
              ),
            ),
            PaiRow(title: 'Wake word', subtitle: phone ? null : wordHint, subtitleLines: 2, trailing: picker),
          ],
        ),
        if (phone)
          const PaiFootnote(
            'Heard on this phone only while the app is open; the audio is scored here and never sent or stored.',
          ),
        const SizedBox(height: 22),
        const PaiGroupLabel('Your own wake word'),
        PaiGroup(
          dividerIndent: 14,
          children: [
            for (final r in catalog.requests)
              PaiRow(
                key: Key('wake-request-${r.id}'),
                title: r.phrase,
                subtitle: detail(r),
                subtitleLines: 2,
                trailing: Text(state(r).$1, style: TextStyle(fontSize: 13, color: state(r).$2)),
              ),
            PaiRow(
              title: 'Ask for my own wake word',
              subtitle: 'An administrator trains it and adds it to the list above',
              subtitleLines: 2,
              trailing: PaiFormButton('Ask…', key: const Key('wake-ask'), onPressed: _askForOwn),
            ),
          ],
        ),
        const PaiFootnote('A request shows here until it is ready, then you can pick it in the list.'),
        if (!widget.listeningSupported) ...[
          const SizedBox(height: 22),
          const PaiNote(
            'This device cannot listen for a wake word. Your choice is still saved for the devices that can.',
            key: Key('wake-unsupported'),
          ),
        ],
      ],
    );
  }
}

/// The quiet "Ask for your own wake word" dialog (board PhoneSettingsWakeWord): the phrase, Cancel, Send request.
class _QuietPhraseDialog extends StatefulWidget {
  const _QuietPhraseDialog();

  @override
  State<_QuietPhraseDialog> createState() => _QuietPhraseDialogState();
}

class _QuietPhraseDialogState extends State<_QuietPhraseDialog> {
  final _controller = TextEditingController();

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    return Dialog(
      backgroundColor: context.design.raised,
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 420),
        child: Padding(
          padding: const EdgeInsets.all(20),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text(
                'Ask for your own wake word',
                style: TextStyle(fontSize: 19, fontWeight: FontWeight.w600, color: p.strong),
              ),
              const SizedBox(height: 10),
              Text(
                'Type the phrase you want, e.g. “Hey Nova”. An administrator trains it for you and adds it to the list; '
                'the request shows here until it is ready.',
                style: TextStyle(fontSize: 14, height: 1.45, color: p.muted),
              ),
              const SizedBox(height: 14),
              PaiTextBox(
                key: const Key('wake-phrase'),
                controller: _controller,
                large: true,
                hint: 'Hey Nova',
                maxLength: 40,
                semanticLabel: 'Phrase',
                onSubmitted: (v) => Navigator.pop(context, v),
              ),
              const SizedBox(height: 16),
              Row(
                children: [
                  Expanded(child: PaiFormButton('Cancel', expand: true, onPressed: () => Navigator.pop(context))),
                  const SizedBox(width: 10),
                  Expanded(
                    child: PaiFormButton(
                      'Send request',
                      key: const Key('wake-send'),
                      primary: true,
                      expand: true,
                      onPressed: () => Navigator.pop(context, _controller.text),
                    ),
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }
}
