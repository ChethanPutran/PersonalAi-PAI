part of 'help_screen.dart';

// The quiet look's Help (boards Help and PhoneHelp, PAI-FE-011): a search field, the topics as cards (rows on a
// phone) that open a page with what the topic can do and a sentence to try, the common questions folding open in
// place, and who to ask. The content is the same static text as the HUD page (help_content.dart): works offline.

/// A topic's tile: a glyph and a colour by what it is about.
(PaiGlyph, Color) _topicTile(String title) {
  final t = title.toLowerCase();
  if (t.startsWith('chat')) return (PaiGlyphs.assistant, PaiTileColors.blue);
  if (t.startsWith('reminders')) return (PaiGlyphs.clock, PaiTileColors.purple);
  if (t.startsWith('camera')) return (PaiGlyphs.camera, PaiTileColors.orange);
  if (t.startsWith('location')) return (PaiGlyphs.pin, PaiTileColors.pink);
  if (t.startsWith('notifications')) return (PaiGlyphs.bell, PaiTileColors.amber);
  if (t.startsWith('clipboard')) return (PaiGlyphs.copy, PaiTileColors.indigo);
  if (t.startsWith('apps')) return (PaiGlyphs.capabilities, PaiTileColors.teal);
  if (t.startsWith('files')) return (PaiGlyphs.folder, PaiTileColors.blue);
  if (t.startsWith('browser')) return (PaiGlyphs.search, PaiTileColors.cyan);
  if (t.startsWith('computer')) return (PaiGlyphs.laptop, PaiTileColors.grey);
  if (t.startsWith('agents')) return (PaiGlyphs.agents, PaiTileColors.purple);
  return (PaiGlyphs.help, PaiTileColors.grey);
}

class _QuietHelp extends StatefulWidget {
  const _QuietHelp();

  @override
  State<_QuietHelp> createState() => _QuietHelpState();
}

class _QuietHelpState extends State<_QuietHelp> {
  String _query = '';

  // The first question starts open, as on the boards.
  final Set<int> _open = {0};

  bool _has(String text) => text.toLowerCase().contains(_query.trim().toLowerCase());

  List<HelpTopic> get _topics => [
    for (final t in kHelpTopics)
      if (_query.trim().isEmpty || _has(t.title) || _has(t.needs) || _has(t.say) || t.can.any(_has)) t,
  ];

  List<(int, String, String)> get _questions => [
    for (var i = 0; i < kHelpQuestions.length; i++)
      if (_query.trim().isEmpty || _has(kHelpQuestions[i].$1) || _has(kHelpQuestions[i].$2))
        (i, kHelpQuestions[i].$1, kHelpQuestions[i].$2),
  ];

  void _openTopic(HelpTopic t) =>
      Navigator.of(context).push<void>(MaterialPageRoute<void>(builder: (_) => _QuietHelpTopic(topic: t)));

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    final canPop = Navigator.of(context).canPop();
    final topics = _topics;
    final questions = _questions;

    final search = Container(
      height: phone ? 38 : 42,
      padding: const EdgeInsets.symmetric(horizontal: 14),
      decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(10)),
      child: Row(
        children: [
          PaiIcon(PaiGlyphs.search, size: 16, color: p.muted),
          const SizedBox(width: 10),
          Expanded(
            child: TextField(
              key: const Key('help-search'),
              onChanged: (v) => setState(() => _query = v),
              textAlignVertical: TextAlignVertical.center,
              style: TextStyle(fontSize: phone ? 16 : 15, color: p.strong),
              decoration: InputDecoration(
                isCollapsed: true,
                filled: false,
                hintText: 'Search help',
                hintStyle: TextStyle(fontSize: phone ? 16 : 15, color: p.faint),
                border: InputBorder.none,
                enabledBorder: InputBorder.none,
                focusedBorder: InputBorder.none,
              ),
            ),
          ),
        ],
      ),
    );

    final Widget topicBlock;
    if (phone) {
      topicBlock = PaiGroup(
        children: [
          for (final t in topics)
            PaiRow(
              key: ValueKey('help-${t.title}'),
              leading: () {
                final (g, c) = _topicTile(t.title);
                return PaiTile(g, color: c);
              }(),
              title: t.title,
              chevron: true,
              onTap: () => _openTopic(t),
            ),
        ],
      );
    } else {
      topicBlock = LayoutBuilder(
        builder: (context, box) {
          const gap = 12.0;
          final w = (box.maxWidth - 2 * gap) / 3;
          return Wrap(
            spacing: gap,
            runSpacing: gap,
            children: [for (final t in topics) SizedBox(width: w, child: _card(context, t))],
          );
        },
      );
    }

    final faq = Container(
      decoration: BoxDecoration(
        color: phone ? d.raised : d.grouped,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: d.hairline),
      ),
      child: Column(
        children: [
          for (var i = 0; i < questions.length; i++) ...[
            if (i > 0) Divider(height: 1, thickness: 1, color: d.hairline, indent: 14, endIndent: phone ? 0 : 14),
            _question(context, questions[i]),
          ],
        ],
      ),
    );

    final contact = Container(
      key: const Key('help-contact'),
      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
      decoration: BoxDecoration(
        color: d.raised,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: d.hairline),
      ),
      child: Row(
        children: [
          PaiTile(PaiGlyphs.mail, color: PaiTileColors.grey),
          const SizedBox(width: 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  'Contact your admin',
                  style: TextStyle(fontSize: phone ? 16 : 14, fontWeight: FontWeight.w600, color: p.strong),
                ),
                Text(
                  'Whoever runs your PAI server can see logs and fix settings',
                  style: TextStyle(fontSize: phone ? 13 : 12.5, color: p.muted),
                ),
              ],
            ),
          ),
        ],
      ),
    );

    final nothing = topics.isEmpty && questions.isEmpty;
    final body = ListView(
      key: const Key('help-list'),
      padding: EdgeInsets.fromLTRB(20, phone ? 4 : 40, 20, 32),
      children: [
        Center(
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 860),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                PaiLargeTitle(phone ? 'Help' : 'How can we help?'),
                SizedBox(height: phone ? 14 : 20),
                search,
                SizedBox(height: phone ? 18 : 24),
                if (nothing)
                  Text(
                    'Nothing matches “$_query”.',
                    key: const Key('help-no-match'),
                    style: TextStyle(fontSize: 13.5, color: p.muted),
                  ),
                if (topics.isNotEmpty) ...[
                  if (phone) _label(context, 'Topics'),
                  topicBlock,
                  SizedBox(height: phone ? 22 : 30),
                ],
                if (questions.isNotEmpty) ...[_label(context, 'Common questions'), faq, const SizedBox(height: 24)],
                contact,
              ],
            ),
          ),
        ),
      ],
    );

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
                child: Align(
                  alignment: Alignment.centerLeft,
                  child: canPop ? _helpBack(context, 'Back') : const SizedBox(height: 44),
                ),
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
                    Expanded(
                      child: Text(
                        'Help',
                        style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
                      ),
                    ),
                    if (canPop)
                      PaiPillButton(
                        key: const Key('help-close'),
                        label: 'Close',
                        filled: false,
                        outlined: true,
                        radius: 8,
                        onPressed: () => Navigator.of(context).maybePop(),
                      ),
                  ],
                ),
              ),
            Expanded(child: body),
          ],
        ),
      ),
    );
  }

  Widget _label(BuildContext context, String text) => Padding(
    padding: const EdgeInsets.only(left: 4, bottom: 8),
    child: Text(
      text,
      style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: context.pai.muted),
    ),
  );

  Widget _card(BuildContext context, HelpTopic t) {
    final d = context.design;
    final p = context.pai;
    final (g, c) = _topicTile(t.title);
    return Material(
      color: d.raised,
      borderRadius: BorderRadius.circular(12),
      child: InkWell(
        key: ValueKey('help-${t.title}'),
        borderRadius: BorderRadius.circular(12),
        onTap: () => _openTopic(t),
        child: Container(
          height: 62,
          padding: const EdgeInsets.symmetric(horizontal: 14),
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(12),
            border: Border.all(color: d.hairline),
          ),
          child: Row(
            children: [
              PaiTile(g, color: c),
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  mainAxisAlignment: MainAxisAlignment.center,
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      t.title,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600, color: p.strong),
                    ),
                    Text(
                      t.needs,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(fontSize: 12.5, color: p.muted),
                    ),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _question(BuildContext context, (int, String, String) q) {
    final p = context.pai;
    final phone = paiIsPhone(context);
    final (i, question, answer) = q;
    final open = _open.contains(i);
    return InkWell(
      key: Key('help-question-$i'),
      onTap: () => setState(() => open ? _open.remove(i) : _open.add(i)),
      child: Padding(
        padding: EdgeInsets.fromLTRB(14, phone ? 14 : 12, 14, phone ? 14 : 12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(
                    question,
                    style: TextStyle(fontSize: phone ? 15.5 : 14, fontWeight: FontWeight.w600, color: p.strong),
                  ),
                ),
                const SizedBox(width: 8),
                PaiIcon(
                  open
                      ? (phone ? PaiGlyphs.chevronUp : PaiGlyphs.chevronDown)
                      : (phone ? PaiGlyphs.chevronDown : PaiGlyphs.chevronRight),
                  size: 14,
                  color: p.muted,
                ),
              ],
            ),
            if (open)
              Padding(
                padding: const EdgeInsets.only(top: 8, right: 24),
                child: Text(
                  answer,
                  key: Key('help-answer-$i'),
                  style: TextStyle(fontSize: phone ? 14.5 : 13.5, height: 1.5, color: p.muted),
                ),
              ),
          ],
        ),
      ),
    );
  }
}

Widget _helpBack(BuildContext context, String label) {
  final d = context.design;
  final phone = paiIsPhone(context);
  return Semantics(
    button: true,
    label: label,
    excludeSemantics: true,
    child: InkWell(
      key: const Key('help-back'),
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
              label,
              style: TextStyle(fontSize: phone ? 16 : 13, fontWeight: FontWeight.w500, color: d.accentText),
            ),
          ],
        ),
      ),
    ),
  );
}

/// One topic: what it needs, what PAI can do with it, and a sentence to try.
class _QuietHelpTopic extends StatelessWidget {
  const _QuietHelpTopic({required this.topic});
  final HelpTopic topic;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    final (g, c) = _topicTile(topic.title);
    return Scaffold(
      backgroundColor: phone ? d.grouped : d.base,
      body: SafeArea(
        bottom: false,
        child: ListView(
          key: Key('help-topic-${topic.title}'),
          padding: EdgeInsets.fromLTRB(20, phone ? 0 : 16, 20, 32),
          children: [
            Align(alignment: Alignment.centerLeft, child: _helpBack(context, 'Help')),
            SizedBox(height: phone ? 6 : 20),
            Center(
              child: ConstrainedBox(
                constraints: const BoxConstraints(maxWidth: 720),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Row(
                      children: [
                        PaiTile(g, color: c, size: 40),
                        const SizedBox(width: 14),
                        Expanded(child: PaiLargeTitle(topic.title, subtitle: topic.needs)),
                      ],
                    ),
                    const SizedBox(height: 22),
                    Padding(
                      padding: const EdgeInsets.only(left: 4, bottom: 8),
                      child: Text(
                        'What PAI can do',
                        style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.muted),
                      ),
                    ),
                    PaiGroup(dividerIndent: 14, children: [for (final x in topic.can) PaiRow(title: x)]),
                    const SizedBox(height: 22),
                    Padding(
                      padding: const EdgeInsets.only(left: 4, bottom: 8),
                      child: Text(
                        'Try saying',
                        style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.muted),
                      ),
                    ),
                    Container(
                      padding: const EdgeInsets.all(14),
                      decoration: BoxDecoration(color: d.selection, borderRadius: BorderRadius.circular(12)),
                      child: Text(
                        '“${topic.say}”',
                        key: const Key('help-say'),
                        style: TextStyle(fontSize: 15, height: 1.45, color: d.accentText),
                      ),
                    ),
                  ],
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
