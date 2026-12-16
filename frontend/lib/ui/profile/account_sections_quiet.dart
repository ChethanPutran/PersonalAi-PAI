part of 'account_sections.dart';

// The quiet look of the three account forms (boards Settings and PhoneSettings, PAI-FE-011): labelled rows in
// grouped cards with the field at the right, the lists as chips with an Add chip, the choices as segments, and
// one Save per form at the bottom right. Loading, saving and what is sent are the HUD forms'.

Widget _qLabel(BuildContext context, String text) => Padding(
  padding: const EdgeInsets.fromLTRB(4, 0, 4, 8),
  child: Text(
    text,
    style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: context.pai.muted),
  ),
);

/// A borderless field that sits at the right of a row; on desktop it gets a light box, as on the board.
Widget _qField(
  BuildContext context, {
  required Key key,
  required TextEditingController controller,
  String? hint,
  int? maxLength,
  FocusNode? focusNode,
  ValueChanged<String>? onSubmitted,
}) {
  final d = context.design;
  final p = context.pai;
  final phone = paiIsPhone(context);
  OutlineInputBorder b(Color c, [double w = 1]) => OutlineInputBorder(
    borderRadius: BorderRadius.circular(7),
    borderSide: BorderSide(color: c, width: w),
  );
  return TextField(
    key: key,
    controller: controller,
    focusNode: focusNode,
    textAlign: TextAlign.right,
    inputFormatters: [if (maxLength != null) LengthLimitingTextInputFormatter(maxLength)],
    onSubmitted: onSubmitted,
    style: TextStyle(fontSize: phone ? 16 : 13.5, color: phone ? p.muted : p.strong),
    decoration: InputDecoration(
      isDense: true,
      hintText: hint,
      hintStyle: TextStyle(fontSize: phone ? 16 : 13.5, color: p.faint),
      filled: !phone,
      fillColor: d.raised,
      contentPadding: phone ? EdgeInsets.zero : const EdgeInsets.symmetric(horizontal: 10, vertical: 7),
      border: phone ? InputBorder.none : b(d.hairline),
      enabledBorder: phone ? InputBorder.none : b(d.hairline),
      focusedBorder: phone ? InputBorder.none : b(d.accent, 1.5),
    ),
  );
}

/// A row with its title on the left and [field] at the right (240 px on desktop, the rest of the row on a phone).
Widget _qFieldRow(BuildContext context, String title, Widget field) {
  final phone = paiIsPhone(context);
  return PaiRow(
    title: title,
    trailing: SizedBox(width: phone ? 170 : 240, child: field),
  );
}

/// The form's Save at the bottom right, with the last result at its left.
Widget _qSave(
  BuildContext context, {
  required Key key,
  required ValueNotifier<bool> dirty,
  required bool saving,
  required VoidCallback onSave,
  required String? message,
  required bool isError,
}) {
  final p = context.pai;
  return Padding(
    padding: const EdgeInsets.only(top: 12),
    child: ValueListenableBuilder<bool>(
      valueListenable: dirty,
      builder: (context, isDirty, _) => Row(
        children: [
          Expanded(
            child: message == null
                ? const SizedBox.shrink()
                : Text(
                    message,
                    key: Key('${(key as ValueKey).value}-message'),
                    style: TextStyle(fontSize: 12.5, color: isError ? p.red : p.green),
                  ),
          ),
          const SizedBox(width: 10),
          PaiPillButton(
            key: key,
            label: saving ? 'Saving…' : 'Save',
            radius: 8,
            onPressed: isDirty && !saving ? onSave : null,
          ),
        ],
      ),
    ),
  );
}

Widget _qProblem(BuildContext context, String message, VoidCallback onRetry) => Container(
  padding: const EdgeInsets.fromLTRB(14, 6, 6, 6),
  decoration: BoxDecoration(
    color: context.design.raised,
    borderRadius: BorderRadius.circular(12),
    border: Border.all(color: context.design.hairline),
  ),
  child: Row(
    children: [
      Expanded(
        child: Text(message, style: TextStyle(fontSize: 13, color: context.pai.red)),
      ),
      TextButton(onPressed: onRetry, child: const Text('Retry')),
    ],
  ),
);

const _qLoading = Padding(padding: EdgeInsets.symmetric(vertical: 16), child: LinearProgressIndicator(minHeight: 2));

extension _QuietDeviceName on _DeviceNameSectionState {
  Widget _quietBuild(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      _qLabel(context, 'This device'),
      PaiGroup(
        dividerIndent: 14,
        children: [
          _qFieldRow(
            context,
            'Device name',
            _qField(
              context,
              key: const Key('device-name-field'),
              controller: _name,
              maxLength: AccountLimits.deviceName,
              onSubmitted: (_) => _save(),
            ),
          ),
        ],
      ),
      Padding(
        padding: const EdgeInsets.fromLTRB(4, 6, 4, 0),
        child: Text(
          'How this device appears in your device list and when PAI asks which device to use.',
          style: TextStyle(fontSize: 12, color: context.pai.muted),
        ),
      ),
      _qSave(
        context,
        key: const Key('device-name-save'),
        dirty: _dirty,
        saving: _saving,
        onSave: _save,
        message: _message,
        isError: _isError,
      ),
    ],
  );
}

extension _QuietAboutYou on _AboutYouSectionState {
  Widget _quietBuild(BuildContext context) {
    if (_loading) return _qLoading;
    if (_saved == null) {
      return _qProblem(context, _message ?? 'Could not load your profile.', () {
        _set(() {
          _loading = true;
          _message = null;
        });
        _load();
      });
    }
    final p = context.pai;
    final now = DateTime.now();
    final offset = now.timeZoneOffset;
    final sign = offset.isNegative ? '-' : '+';
    final hh = offset.abs().inHours.toString().padLeft(2, '0');
    final mm = (offset.abs().inMinutes % 60).toString().padLeft(2, '0');
    final style = (Theme.of(context).textTheme.bodyMedium ?? const TextStyle()).copyWith(
      fontSize: paiIsPhone(context) ? 16 : 13.5,
      color: p.muted,
    );
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        _qLabel(context, 'Profile'),
        PaiGroup(
          dividerIndent: 14,
          children: [
            _qFieldRow(
              context,
              'Your name',
              _qField(
                context,
                key: const Key('display-name-field'),
                controller: _name,
                hint: 'Your full name',
                maxLength: AccountLimits.displayName,
              ),
            ),
          ],
        ),
        const SizedBox(height: 20),
        _qLabel(context, 'Language and time'),
        PaiGroup(
          dividerIndent: 14,
          children: [
            PaiRow(
              title: 'Language',
              trailing: DropdownButtonHideUnderline(
                child: DropdownButton<String>(
                  key: const Key('locale-field'),
                  value: _locale,
                  style: style,
                  isDense: true,
                  icon: Padding(
                    padding: const EdgeInsets.only(left: 6),
                    child: PaiIcon(PaiGlyphs.chevronUpDown, size: 12, color: p.muted),
                  ),
                  items: [for (final l in _locales) DropdownMenuItem(value: l.$1, child: Text(l.$2))],
                  onChanged: (v) {
                    _set(() => _locale = v ?? '');
                    _recompute();
                  },
                ),
              ),
            ),
            _qFieldRow(context, 'Time zone', _QuietTimeZoneField(controller: _tz, focusNode: _tzFocus)),
          ],
        ),
        Padding(
          padding: const EdgeInsets.fromLTRB(4, 6, 4, 0),
          child: Text(
            'This device: ${now.timeZoneName} (UTC$sign$hh:$mm). Used for reminders and schedules.',
            style: TextStyle(fontSize: 12, color: p.muted),
          ),
        ),
        _qSave(
          context,
          key: const Key('about-you-save'),
          dirty: _dirty,
          saving: _saving,
          onSave: _save,
          message: _message,
          isError: _isError,
        ),
      ],
    );
  }
}

/// The time zone field of the quiet form: type to search the common IANA names, or type any valid one.
class _QuietTimeZoneField extends StatelessWidget {
  const _QuietTimeZoneField({required this.controller, required this.focusNode});
  final TextEditingController controller;
  final FocusNode focusNode;

  @override
  Widget build(BuildContext context) {
    return RawAutocomplete<String>(
      textEditingController: controller,
      focusNode: focusNode,
      optionsBuilder: (v) {
        final q = v.text.trim().toLowerCase().replaceAll(' ', '_');
        if (q.isEmpty) return const Iterable<String>.empty();
        return _commonZones.where((z) => z.toLowerCase().contains(q)).take(8);
      },
      fieldViewBuilder: (context, c, f, onSubmit) => _qField(
        context,
        key: const Key('timezone-field'),
        controller: c,
        focusNode: f,
        hint: 'e.g. Asia/Kolkata',
        onSubmitted: (_) => onSubmit(),
      ),
      optionsViewBuilder: (context, onSelected, options) => Align(
        alignment: Alignment.topLeft,
        child: Material(
          elevation: 4,
          color: context.design.raised,
          borderRadius: BorderRadius.circular(10),
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxHeight: 220, maxWidth: 260),
            child: ListView(
              padding: EdgeInsets.zero,
              shrinkWrap: true,
              children: [for (final o in options) ListTile(dense: true, title: Text(o), onTap: () => onSelected(o))],
            ),
          ),
        ),
      ),
    );
  }
}

extension _QuietPersonalization on _PersonalizationSectionState {
  Widget _quietBuild(BuildContext context) {
    if (_loading) return _qLoading;
    if (_loadFailed) return _qProblem(context, _message ?? 'Could not load.', _load);
    final p = context.pai;
    final d = _draft;
    String cap(String s) => s[0].toUpperCase() + s.substring(1);

    Widget chips(String title, String keyPrefix, List<String> values, ValueChanged<List<String>> onChanged) => Padding(
      padding: const EdgeInsets.fromLTRB(14, 10, 14, 12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            title,
            style: TextStyle(fontSize: paiIsPhone(context) ? 16 : 14, color: p.strong),
          ),
          const SizedBox(height: 8),
          _QuietChips(keyPrefix: keyPrefix, values: values, onChanged: onChanged),
        ],
      ),
    );

    Widget choice(String title, String keyPrefix, List<String> options, String value, ValueChanged<String> onPick) =>
        PaiRow(
          title: title,
          trailing: PaiSegments<String>(
            items: [for (final o in options) (o, cap(o), Key('$keyPrefix-$o'))],
            value: value,
            onChanged: onPick,
          ),
        );

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        _qLabel(context, 'How PAI talks to you'),
        PaiGroup(
          dividerIndent: 14,
          children: [
            _qFieldRow(
              context,
              'What should PAI call you?',
              _qField(
                context,
                key: const Key('preferred-name-field'),
                controller: _preferred,
                hint: 'A first name or nickname',
                maxLength: AccountLimits.preferredName,
              ),
            ),
            _qFieldRow(
              context,
              'What do you do?',
              _qField(
                context,
                key: const Key('occupation-field'),
                controller: _occupation,
                hint: 'Research engineer',
                maxLength: AccountLimits.occupation,
              ),
            ),
            choice('Tone', 'tone', personalizationTones, d.tone, (v) => _update((d) => d.copyWith(tone: v))),
            choice('Detail', 'detail', personalizationDetails, d.detail, (v) => _update((d) => d.copyWith(detail: v))),
          ],
        ),
        const SizedBox(height: 20),
        _qLabel(context, 'What you like'),
        Container(
          decoration: BoxDecoration(
            color: context.design.grouped,
            borderRadius: BorderRadius.circular(12),
            border: Border.all(color: context.design.hairline),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              chips('Interests', 'interests', d.interests, (v) => _update((d) => d.copyWith(interests: v))),
              Divider(height: 1, thickness: 1, color: context.design.hairline),
              chips('Likes', 'likes', d.likes, (v) => _update((d) => d.copyWith(likes: v))),
              Divider(height: 1, thickness: 1, color: context.design.hairline),
              chips('Dislikes', 'dislikes', d.dislikes, (v) => _update((d) => d.copyWith(dislikes: v))),
              Divider(height: 1, thickness: 1, color: context.design.hairline),
              chips('Hobbies', 'hobbies', d.hobbies, (v) => _update((d) => d.copyWith(hobbies: v))),
            ],
          ),
        ),
        const SizedBox(height: 20),
        _qLabel(context, 'Anything else PAI should know about you'),
        TextField(
          key: const Key('about-field'),
          controller: _about,
          maxLines: 4,
          minLines: 3,
          inputFormatters: [LengthLimitingTextInputFormatter(AccountLimits.about)],
          style: TextStyle(fontSize: 14, height: 1.45, color: p.strong),
          decoration: InputDecoration(
            filled: true,
            fillColor: context.design.raised,
            contentPadding: const EdgeInsets.all(12),
            border: OutlineInputBorder(
              borderRadius: BorderRadius.circular(12),
              borderSide: BorderSide(color: context.design.hairline),
            ),
            enabledBorder: OutlineInputBorder(
              borderRadius: BorderRadius.circular(12),
              borderSide: BorderSide(color: context.design.hairline),
            ),
            focusedBorder: OutlineInputBorder(
              borderRadius: BorderRadius.circular(12),
              borderSide: BorderSide(color: context.design.accent, width: 1.5),
            ),
          ),
        ),
        Padding(
          padding: const EdgeInsets.fromLTRB(4, 8, 4, 0),
          child: Row(
            children: [
              Expanded(
                child: Text(
                  'Only used to personalise PAI\'s replies to you. Nothing here is shared.',
                  style: TextStyle(fontSize: 12, color: p.muted),
                ),
              ),
              TextButton(
                key: const Key('personalization-clear'),
                onPressed: _clearAll,
                child: Text('Clear everything', style: TextStyle(fontSize: 12.5, color: p.red)),
              ),
            ],
          ),
        ),
        _qSave(
          context,
          key: const Key('personalization-save'),
          dirty: _dirty,
          saving: _saving,
          onSave: _save,
          message: _message,
          isError: _isError,
        ),
      ],
    );
  }
}

/// Words as chips with a remove x, and an Add chip that turns into a small field (enter or comma adds; a pasted
/// "a, b" adds both; case-insensitive duplicates are ignored, as in the HUD [ChipInput]).
class _QuietChips extends StatefulWidget {
  const _QuietChips({required this.keyPrefix, required this.values, required this.onChanged});
  final String keyPrefix;
  final List<String> values;
  final ValueChanged<List<String>> onChanged;

  @override
  State<_QuietChips> createState() => _QuietChipsState();
}

class _QuietChipsState extends State<_QuietChips> {
  final _text = TextEditingController();
  final _focus = FocusNode();
  bool _adding = false;

  @override
  void dispose() {
    _text.dispose();
    _focus.dispose();
    super.dispose();
  }

  void _commit(String raw) {
    final next = List<String>.of(widget.values);
    for (final part in raw.split(',')) {
      final w = part.trim();
      if (w.isEmpty || w.length > AccountLimits.chip || next.length >= AccountLimits.chips) continue;
      if (next.any((x) => x.toLowerCase() == w.toLowerCase())) continue;
      next.add(w);
    }
    _text.clear();
    if (next.length != widget.values.length) widget.onChanged(next);
  }

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    Widget pill({required Widget child, bool dashed = false, Key? key, VoidCallback? onTap}) => Material(
      color: dashed ? Colors.transparent : d.raised,
      shape: StadiumBorder(side: BorderSide(color: dashed ? d.hairlineStrong : d.hairline)),
      child: InkWell(
        key: key,
        customBorder: const StadiumBorder(),
        onTap: onTap,
        child: Padding(padding: const EdgeInsets.symmetric(horizontal: 11, vertical: 5), child: child),
      ),
    );
    return Wrap(
      spacing: 6,
      runSpacing: 6,
      crossAxisAlignment: WrapCrossAlignment.center,
      children: [
        for (final v in widget.values)
          pill(
            key: Key('${widget.keyPrefix}-chip-$v'),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Text(
                  v,
                  style: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: p.strong),
                ),
                const SizedBox(width: 4),
                Semantics(
                  button: true,
                  label: 'Remove $v',
                  child: GestureDetector(
                    key: Key('${widget.keyPrefix}-remove-$v'),
                    onTap: () => widget.onChanged([
                      for (final x in widget.values)
                        if (x != v) x,
                    ]),
                    child: PaiIcon(PaiGlyphs.close, size: 11, color: p.muted),
                  ),
                ),
              ],
            ),
          ),
        if (_adding)
          SizedBox(
            width: 150,
            child: TextField(
              key: Key('${widget.keyPrefix}-input'),
              controller: _text,
              focusNode: _focus,
              autofocus: true,
              style: TextStyle(fontSize: 13, color: p.strong),
              decoration: InputDecoration(
                isDense: true,
                hintText: 'Add one…',
                contentPadding: const EdgeInsets.symmetric(horizontal: 11, vertical: 7),
                border: OutlineInputBorder(borderRadius: BorderRadius.circular(20)),
              ),
              onChanged: (s) {
                if (s.contains(',')) _commit(s);
              },
              onSubmitted: (s) {
                _commit(s);
                setState(() => _adding = false);
              },
              onTapOutside: (_) {
                _commit(_text.text);
                setState(() => _adding = false);
              },
            ),
          )
        else
          pill(
            key: Key('${widget.keyPrefix}-add'),
            dashed: true,
            onTap: () => setState(() => _adding = true),
            child: Text(
              'Add',
              style: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: d.accentText),
            ),
          ),
      ],
    );
  }
}
