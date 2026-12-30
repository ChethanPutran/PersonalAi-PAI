import 'package:flutter/material.dart';
import 'package:pai_mobile/models/chat.dart';

import '../../chat/chat_attachments.dart';
import '../../chat/request_progress.dart';
import '../skills/skill_checklist_card.dart';
import '../theme/theme.dart';
import '../widgets/hud/blinking_cursor.dart';
import '../widgets/markdown/markdown.dart';
import '../widgets/pai/pai.dart';

/// The quiet look's Assistant pieces, drawn after the reviewed mockups ("Assistant" on desktop, "PhoneAssistant"):
/// the conversation list, the messages (the user's in an accent bubble, PAI's as plain text beside its mark), the plan
/// card of a request's steps, and the phone's one-line composer. The HUD look keeps its own widgets in chat_screen.dart.

const _months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

String _hm(DateTime t) => '${t.hour.toString().padLeft(2, '0')}:${t.minute.toString().padLeft(2, '0')}';

bool _sameDay(DateTime a, DateTime b) => a.year == b.year && a.month == b.month && a.day == b.day;

/// "Today 18:42", "Yesterday 09:10" or "12 Mar 09:10": the stamp over a day's first message (phone).
String chatDayLabel(DateTime t, DateTime now) {
  final l = t.toLocal();
  final n = now.toLocal();
  if (_sameDay(l, n)) return 'Today ${_hm(l)}';
  if (_sameDay(l, n.subtract(const Duration(days: 1)))) return 'Yesterday ${_hm(l)}';
  return '${l.day} ${_months[l.month - 1]} ${_hm(l)}';
}

/// The second line of a conversation in the list: its newest message when the server sent one, else how many
/// messages and when the last one came.
String chatSnippet(ChatSessionSummary s, DateTime now) {
  final preview = s.preview;
  if (preview != null) return preview;
  final count = '${s.messageCount} message${s.messageCount == 1 ? '' : 's'}';
  final at = s.lastMessageAt?.toLocal();
  if (at == null) return count;
  final n = now.toLocal();
  final when = _sameDay(at, n) ? _hm(at) : '${at.day} ${_months[at.month - 1]}';
  return '$count · $when';
}

/// "Chats": the user's conversations, today's first, with a search box. A column of the desktop Assistant (260 px,
/// soft background) and the phone's drawer.
class QuietChatsPane extends StatefulWidget {
  const QuietChatsPane({
    super.key,
    required this.sessions,
    required this.currentId,
    required this.onOpen,
    required this.onNew,
    required this.now,
    this.onVoice,
    this.onRename,
    this.onDelete,
  });

  final List<ChatSessionSummary> sessions;
  final String? currentId;
  final ValueChanged<ChatSessionSummary> onOpen;
  final VoidCallback onNew;
  final DateTime now;

  /// Shown as a button beside "New chat" where the conversation has no header of its own (phone drawer).
  final VoidCallback? onVoice;

  /// Renames a conversation (asks for the new name). Null hides the action.
  final ValueChanged<ChatSessionSummary>? onRename;

  /// Deletes a conversation (asks first). Null hides the action.
  final ValueChanged<ChatSessionSummary>? onDelete;

  @override
  State<QuietChatsPane> createState() => _QuietChatsPaneState();
}

class _QuietChatsPaneState extends State<QuietChatsPane> {
  final _search = TextEditingController();

  @override
  void dispose() {
    _search.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final q = _search.text.trim().toLowerCase();
    final shown = [
      for (final s in widget.sessions)
        if (q.isEmpty || s.title.toLowerCase().contains(q)) s,
    ];
    final today = [
      for (final s in shown)
        if (s.lastMessageAt != null && _sameDay(s.lastMessageAt!.toLocal(), widget.now.toLocal())) s,
    ];
    final earlier = [
      for (final s in shown)
        if (!today.contains(s)) s,
    ];

    Widget label(String text, {double top = 10}) => Padding(
      padding: EdgeInsets.fromLTRB(10, top, 10, 4),
      child: Text(
        text,
        style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600, color: p.faint),
      ),
    );

    return Container(
      color: d.sunken,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Container(
            height: 52,
            padding: const EdgeInsets.fromLTRB(18, 0, 12, 0),
            decoration: BoxDecoration(
              border: Border(bottom: BorderSide(color: d.hairline)),
            ),
            child: Row(
              children: [
                Expanded(
                  child: Semantics(
                    header: true,
                    child: Text(
                      'Chats',
                      style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
                    ),
                  ),
                ),
                if (widget.onVoice != null)
                  PaiIconButton(
                    key: const Key('chats-voice'),
                    glyph: PaiGlyphs.waveform,
                    tooltip: 'Voice conversation',
                    onPressed: widget.onVoice,
                    size: 30,
                    round: false,
                  ),
                _AccentIconButton(
                  key: const Key('chats-new'),
                  glyph: PaiGlyphs.edit,
                  tooltip: 'New chat',
                  onPressed: widget.onNew,
                ),
              ],
            ),
          ),
          Padding(
            padding: const EdgeInsets.fromLTRB(12, 12, 12, 4),
            child: SizedBox(
              height: 30,
              child: TextField(
                key: const Key('chats-search'),
                controller: _search,
                onChanged: (_) => setState(() {}),
                style: TextStyle(fontSize: 13, color: p.strong),
                textAlignVertical: TextAlignVertical.center,
                decoration: InputDecoration(
                  hintText: 'Search chats',
                  hintStyle: TextStyle(fontSize: 13, color: p.faint),
                  isDense: true,
                  filled: true,
                  fillColor: d.field,
                  contentPadding: EdgeInsets.zero,
                  prefixIcon: Padding(
                    padding: const EdgeInsets.only(left: 10, right: 8),
                    child: PaiIcon(PaiGlyphs.search, size: 15, color: p.faint),
                  ),
                  prefixIconConstraints: const BoxConstraints(minWidth: 0, minHeight: 0),
                  border: OutlineInputBorder(borderRadius: BorderRadius.circular(8), borderSide: BorderSide.none),
                  enabledBorder: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(8),
                    borderSide: BorderSide.none,
                  ),
                  focusedBorder: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(8),
                    borderSide: BorderSide(color: d.accent.withValues(alpha: 0.6)),
                  ),
                ),
              ),
            ),
          ),
          Expanded(
            child: shown.isEmpty
                ? Padding(
                    padding: const EdgeInsets.all(20),
                    child: Text(
                      widget.sessions.isEmpty ? 'No chats yet. What you ask PAI is kept here.' : 'No chat matches.',
                      textAlign: TextAlign.center,
                      style: TextStyle(fontSize: 13, color: p.muted),
                    ),
                  )
                : ListView(
                    padding: const EdgeInsets.fromLTRB(8, 4, 8, 12),
                    children: [
                      if (today.isNotEmpty) label('Today'),
                      for (final s in today) _row(context, s),
                      if (earlier.isNotEmpty) label('Earlier', top: today.isEmpty ? 10 : 14),
                      for (final s in earlier) _row(context, s),
                    ],
                  ),
          ),
        ],
      ),
    );
  }

  Widget _row(BuildContext context, ChatSessionSummary s) => QuietChatRow(
    key: ValueKey('chat-row-${s.id}'),
    session: s,
    selected: s.id == widget.currentId,
    now: widget.now,
    onOpen: () => widget.onOpen(s),
    onRename: widget.onRename == null ? null : () => widget.onRename!(s),
    onDelete: widget.onDelete == null ? null : () => widget.onDelete!(s),
  );
}

/// One conversation in the list: its title over its last line. Rename and Delete sit at its right: on a desktop
/// they appear while the pointer is over the row or the keyboard is inside it (and a right click opens them as a
/// menu); on a phone a "more" button opens them, and so does a long press.
class QuietChatRow extends StatefulWidget {
  const QuietChatRow({
    super.key,
    required this.session,
    required this.selected,
    required this.now,
    required this.onOpen,
    this.onRename,
    this.onDelete,
  });

  final ChatSessionSummary session;
  final bool selected;
  final DateTime now;
  final VoidCallback onOpen;
  final VoidCallback? onRename;
  final VoidCallback? onDelete;

  @override
  State<QuietChatRow> createState() => _QuietChatRowState();
}

class _QuietChatRowState extends State<QuietChatRow> {
  bool _hover = false;
  bool _focus = false;

  bool get _hasActions => widget.onRename != null || widget.onDelete != null;

  Future<void> _menuAt(Offset global) async {
    final overlay = Overlay.of(context).context.findRenderObject()! as RenderBox;
    final p = context.pai;
    final picked = await showMenu<String>(
      context: context,
      position: RelativeRect.fromRect(global & const Size(1, 1), Offset.zero & overlay.size),
      items: [
        if (widget.onRename != null)
          PopupMenuItem(
            key: Key('chat-row-menu-rename-${widget.session.id}'),
            value: 'rename',
            child: Row(
              children: [
                PaiIcon(PaiGlyphs.edit, size: 16, color: p.muted),
                const SizedBox(width: 10),
                const Text('Rename'),
              ],
            ),
          ),
        if (widget.onDelete != null)
          PopupMenuItem(
            key: Key('chat-row-menu-delete-${widget.session.id}'),
            value: 'delete',
            child: Row(
              children: [
                PaiIcon(PaiGlyphs.trash, size: 16, color: p.red),
                const SizedBox(width: 10),
                Text('Delete', style: TextStyle(color: p.red)),
              ],
            ),
          ),
      ],
    );
    if (picked == 'rename') widget.onRename?.call();
    if (picked == 'delete') widget.onDelete?.call();
  }

  void _menuBelow(BuildContext buttonContext) {
    final box = buttonContext.findRenderObject()! as RenderBox;
    _menuAt(box.localToGlobal(Offset(0, box.size.height)));
  }

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final s = widget.session;
    final phone = paiIsPhone(context);
    final showIcons = _hasActions && !phone && (_hover || _focus);
    final text = Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          s.title,
          maxLines: 1,
          overflow: TextOverflow.ellipsis,
          style: TextStyle(fontSize: 13.5, height: 1.25, fontWeight: FontWeight.w500, color: p.strong),
        ),
        const SizedBox(height: 2),
        Text(
          chatSnippet(s, widget.now),
          maxLines: 1,
          overflow: TextOverflow.ellipsis,
          style: TextStyle(fontSize: 12, height: 1.25, color: p.muted),
        ),
      ],
    );
    final rowColor = widget.selected ? d.selection : (_hover ? d.field : d.sunken);
    return Padding(
      padding: const EdgeInsets.only(bottom: 2),
      child: Focus(
        canRequestFocus: false,
        skipTraversal: true,
        onFocusChange: (f) => setState(() => _focus = f),
        child: MouseRegion(
          onEnter: (_) => setState(() => _hover = true),
          onExit: (_) => setState(() => _hover = false),
          child: Stack(
            // The row keeps the list's full width (a loose Stack would shrink the highlight to the text).
            fit: StackFit.passthrough,
            children: [
              Semantics(
                selected: widget.selected,
                button: true,
                child: Material(
                  color: widget.selected ? d.selection : Colors.transparent,
                  borderRadius: BorderRadius.circular(8),
                  child: InkWell(
                    key: Key('chat-session-${s.id}'),
                    borderRadius: BorderRadius.circular(8),
                    hoverColor: d.field,
                    onTap: widget.onOpen,
                    onLongPress: _hasActions ? () => _menuBelow(context) : null,
                    onSecondaryTapDown: _hasActions && !phone ? (e) => _menuAt(e.globalPosition) : null,
                    child: Padding(padding: EdgeInsets.fromLTRB(10, 8, phone && _hasActions ? 36 : 10, 8), child: text),
                  ),
                ),
              ),
              if (_hasActions && phone)
                Positioned(
                  right: 2,
                  top: 0,
                  bottom: 0,
                  child: Center(
                    child: Builder(
                      builder: (bc) => PaiIconButton(
                        key: Key('chat-row-more-${s.id}'),
                        glyph: PaiGlyphs.more,
                        tooltip: 'Rename or delete "${s.title}"',
                        onPressed: () => _menuBelow(bc),
                        size: 30,
                        round: false,
                      ),
                    ),
                  ),
                ),
              if (_hasActions && !phone)
                Positioned(
                  right: 4,
                  top: 0,
                  bottom: 0,
                  // Hidden but still in the focus order, so a keyboard user can reach them; shown on hover/focus.
                  child: IgnorePointer(
                    ignoring: !showIcons,
                    child: Opacity(
                      opacity: showIcons ? 1 : 0,
                      child: Center(
                        child: DecoratedBox(
                          decoration: BoxDecoration(color: rowColor, borderRadius: BorderRadius.circular(6)),
                          child: Row(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              if (widget.onRename != null)
                                PaiIconButton(
                                  key: Key('chat-row-rename-${s.id}'),
                                  glyph: PaiGlyphs.edit,
                                  tooltip: 'Rename "${s.title}"',
                                  onPressed: widget.onRename,
                                  size: 26,
                                  round: false,
                                ),
                              if (widget.onDelete != null)
                                PaiIconButton(
                                  key: Key('chat-row-delete-${s.id}'),
                                  glyph: PaiGlyphs.trash,
                                  tooltip: 'Delete "${s.title}"',
                                  onPressed: widget.onDelete,
                                  size: 26,
                                  round: false,
                                ),
                            ],
                          ),
                        ),
                      ),
                    ),
                  ),
                ),
            ],
          ),
        ),
      ),
    );
  }
}

/// A square icon button drawn in the accent text colour (New chat, the phone header's buttons).
class _AccentIconButton extends StatelessWidget {
  const _AccentIconButton({super.key, required this.glyph, required this.tooltip, required this.onPressed});
  final PaiGlyph glyph;
  final String tooltip;
  final VoidCallback? onPressed;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    final size = phone ? 44.0 : 30.0;
    final r = BorderRadius.circular(phone ? 22 : 8);
    return Tooltip(
      message: tooltip,
      child: Semantics(
        button: true,
        label: tooltip,
        excludeSemantics: true,
        child: Material(
          color: Colors.transparent,
          borderRadius: r,
          child: InkWell(
            onTap: onPressed,
            borderRadius: r,
            hoverColor: d.field,
            child: SizedBox.square(
              dimension: size,
              child: Center(
                child: PaiIcon(glyph, size: phone ? 22 : 18, color: d.accentText),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// The desktop conversation header: the chat's title, the voice-conversation button and a "More" menu.
class QuietChatHeader extends StatelessWidget {
  const QuietChatHeader({
    super.key,
    required this.title,
    required this.onVoice,
    required this.onNew,
    this.onRename,
    this.onDelete,
    this.onShowChats,
  });

  final String title;
  final VoidCallback onVoice;
  final VoidCallback onNew;

  /// Renames the open chat (asks for the name); null while it has no messages on the server.
  final VoidCallback? onRename;

  /// Deletes the open chat (asks first); null while it has no messages on the server.
  final VoidCallback? onDelete;

  /// Opens the conversation list where it is not shown beside the chat (tablet width).
  final VoidCallback? onShowChats;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return Container(
      height: 52,
      padding: EdgeInsets.fromLTRB(onShowChats == null ? 28 : 12, 0, 20, 0),
      decoration: BoxDecoration(
        border: Border(bottom: BorderSide(color: d.hairline)),
      ),
      child: Row(
        children: [
          if (onShowChats != null) ...[
            PaiIconButton(
              key: const Key('chat-show-chats'),
              glyph: PaiGlyphs.menu,
              tooltip: 'Chats',
              onPressed: onShowChats,
              round: false,
            ),
            const SizedBox(width: 8),
          ],
          Expanded(
            child: Semantics(
              header: true,
              child: Text(
                title,
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
              ),
            ),
          ),
          const SizedBox(width: 10),
          PaiIconButton(
            key: const Key('chat-voice'),
            glyph: PaiGlyphs.waveform,
            tooltip: 'Voice conversation',
            onPressed: onVoice,
            round: false,
          ),
          const SizedBox(width: 4),
          MenuAnchor(
            builder: (context, controller, _) => PaiIconButton(
              key: const Key('chat-more'),
              glyph: PaiGlyphs.more,
              tooltip: 'More',
              onPressed: () => controller.isOpen ? controller.close() : controller.open(),
              round: false,
            ),
            menuChildren: [
              MenuItemButton(
                key: const Key('chat-menu-new'),
                leadingIcon: PaiIcon(PaiGlyphs.edit, size: 16, color: p.muted),
                onPressed: onNew,
                child: const Text('New chat'),
              ),
              MenuItemButton(
                key: const Key('chat-menu-rename'),
                leadingIcon: PaiIcon(PaiGlyphs.edit, size: 16, color: onRename == null ? p.faint : p.muted),
                onPressed: onRename,
                child: const Text('Rename this chat'),
              ),
              MenuItemButton(
                key: const Key('chat-menu-delete'),
                leadingIcon: PaiIcon(PaiGlyphs.trash, size: 16, color: onDelete == null ? p.faint : p.red),
                onPressed: onDelete,
                child: Text('Delete this chat', style: TextStyle(color: onDelete == null ? null : p.red)),
              ),
            ],
          ),
        ],
      ),
    );
  }
}

/// The phone's conversation header (56 px): the list button, "Assistant" over the chat's title, and New chat.
class QuietPhoneChatHeader extends StatelessWidget {
  const QuietPhoneChatHeader({
    super.key,
    required this.subtitle,
    required this.onShowChats,
    required this.onNew,
    this.onRename,
    this.onDelete,
  });
  final String subtitle;
  final VoidCallback onShowChats;
  final VoidCallback onNew;

  /// Rename / delete the open chat, from a "more" menu; both null (a new, empty chat) hides the menu.
  final VoidCallback? onRename;
  final VoidCallback? onDelete;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return Container(
      height: 56,
      padding: const EdgeInsets.symmetric(horizontal: 8),
      decoration: BoxDecoration(
        color: d.base,
        border: Border(bottom: BorderSide(color: d.hairline)),
      ),
      child: Row(
        children: [
          _AccentIconButton(
            key: const Key('chat-show-chats'),
            glyph: PaiGlyphs.menu,
            tooltip: 'Chats',
            onPressed: onShowChats,
          ),
          const SizedBox(width: 4),
          Expanded(
            child: Semantics(
              header: true,
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Text(
                    'Assistant',
                    style: TextStyle(fontSize: 16, fontWeight: FontWeight.w600, color: p.strong),
                  ),
                  Text(
                    subtitle,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: 11.5, color: p.muted),
                  ),
                ],
              ),
            ),
          ),
          const SizedBox(width: 4),
          if (onRename != null || onDelete != null)
            MenuAnchor(
              builder: (context, controller, _) => _AccentIconButton(
                key: const Key('chat-more'),
                glyph: PaiGlyphs.more,
                tooltip: 'More',
                onPressed: () => controller.isOpen ? controller.close() : controller.open(),
              ),
              menuChildren: [
                MenuItemButton(
                  key: const Key('chat-menu-rename'),
                  leadingIcon: PaiIcon(PaiGlyphs.edit, size: 16, color: p.muted),
                  onPressed: onRename,
                  child: const Text('Rename this chat'),
                ),
                MenuItemButton(
                  key: const Key('chat-menu-delete'),
                  leadingIcon: PaiIcon(PaiGlyphs.trash, size: 16, color: p.red),
                  onPressed: onDelete,
                  child: Text('Delete this chat', style: TextStyle(color: p.red)),
                ),
              ],
            ),
          _AccentIconButton(key: const Key('chat-new'), glyph: PaiGlyphs.edit, tooltip: 'New chat', onPressed: onNew),
        ],
      ),
    );
  }
}

/// The stamp over the first message of a day (phone): "Today 18:42".
class QuietDayStamp extends StatelessWidget {
  const QuietDayStamp(this.label, {super.key});
  final String label;

  @override
  Widget build(BuildContext context) => Center(
    child: Text(
      label,
      style: TextStyle(fontSize: 12, fontWeight: FontWeight.w500, color: context.pai.faint),
    ),
  );
}

/// What the user wrote: files sent with it as small cards, then the text in an accent bubble at the right.
class QuietUserMessage extends StatelessWidget {
  const QuietUserMessage({super.key, required this.message, this.actions});

  /// Copy and Edit, under the bubble.
  final Widget? actions;
  final ChatMessage message;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    return LayoutBuilder(
      builder: (context, c) => Align(
        alignment: Alignment.centerRight,
        child: ConstrainedBox(
          constraints: BoxConstraints(maxWidth: c.maxWidth * 0.78),
          child: Semantics(
            container: true,
            label: 'You said',
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.end,
              mainAxisSize: MainAxisSize.min,
              children: [
                for (final name in message.attachments) ...[
                  Container(
                    key: Key('sent-attachment-$name'),
                    padding: phone
                        ? const EdgeInsets.symmetric(horizontal: 10, vertical: 8)
                        : const EdgeInsets.fromLTRB(8, 6, 10, 6),
                    decoration: BoxDecoration(
                      color: d.raised,
                      borderRadius: BorderRadius.circular(phone ? 12 : 10),
                      border: Border.all(color: d.hairline),
                    ),
                    child: Row(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        PaiTile(PaiGlyphs.file, color: PaiTileColors.orange, size: phone ? 24 : 22),
                        const SizedBox(width: 8),
                        Flexible(
                          child: Text(
                            name,
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: TextStyle(fontSize: phone ? 13 : 12.5, fontWeight: FontWeight.w500, color: p.strong),
                          ),
                        ),
                        if (message.attachmentSizes[name] case final size?) ...[
                          const SizedBox(width: 6),
                          Text(
                            fileSizeLabel(size),
                            style: TextStyle(fontSize: phone ? 12.5 : 12, color: p.faint),
                          ),
                        ],
                      ],
                    ),
                  ),
                  const SizedBox(height: 6),
                ],
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                  decoration: BoxDecoration(
                    color: d.accent,
                    borderRadius: const BorderRadius.only(
                      topLeft: Radius.circular(18),
                      topRight: Radius.circular(18),
                      bottomLeft: Radius.circular(18),
                      bottomRight: Radius.circular(4),
                    ),
                  ),
                  // What the user typed is shown verbatim (never interpreted as markdown).
                  child: SelectableText(
                    message.content,
                    style: TextStyle(fontSize: phone ? 15 : 14.5, height: phone ? 1.4 : 1.45, color: d.onAccent),
                  ),
                ),
                ?actions,
              ],
            ),
          ),
        ),
      ),
    );
  }
}

/// PAI's mark beside its messages: the accent square (a circle on phones) with the brand glyph.
class QuietAssistantMark extends StatelessWidget {
  const QuietAssistantMark({super.key});

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    return Container(
      width: 28,
      height: 28,
      decoration: BoxDecoration(color: d.accent, borderRadius: BorderRadius.circular(phone ? 14 : 8)),
      alignment: Alignment.center,
      child: PaiIcon(PaiGlyphs.brand, size: phone ? 15 : 16, color: d.onAccent, strokeWidth: 2.2),
    );
  }
}

/// What PAI said: its mark, then the plan of the request (when it ran steps) and the reply as text, no bubble.
class QuietAssistantMessage extends StatelessWidget {
  const QuietAssistantMessage({
    super.key,
    required this.message,
    this.streaming = false,
    this.progress,
    this.onShowSteps,
    this.approval,
    this.actions,
    this.footer,
  });

  /// Copy, under the finished reply.
  final Widget? actions;

  /// Shown under the finished reply ("Save as skill").
  final Widget? footer;

  /// An approval this request waits for, shown under its plan ([QuietApprovalCard]).
  final Widget? approval;

  /// Null while the reply has not started: only the progress is shown.
  final ChatMessage? message;
  final bool streaming;
  final RequestProgress? progress;
  final VoidCallback? onShowSteps;

  @override
  Widget build(BuildContext context) {
    final phone = paiIsPhone(context);
    final p = context.pai;
    final m = message;
    final theme = Theme.of(context);
    final body = TextStyle(fontSize: phone ? 15 : 14.5, height: phone ? 1.5 : 1.55, color: p.strong);
    return Semantics(
      container: true,
      label: 'Assistant said',
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const QuietAssistantMark(),
          SizedBox(width: phone ? 10 : 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              mainAxisSize: MainAxisSize.min,
              children: [
                if (progress != null) SkillChecklistCard(progress: progress!),
                if (progress != null)
                  QuietPlanCard(progress: progress!, onDetails: onShowSteps, live: m == null || streaming),
                if (approval != null) ...[if (progress != null) SizedBox(height: phone ? 10 : 12), approval!],
                if ((progress != null || approval != null) && m != null && m.content.isNotEmpty)
                  SizedBox(height: phone ? 10 : 12),
                if (m != null && m.content.isNotEmpty)
                  Padding(
                    padding: EdgeInsets.only(top: progress == null ? 3 : 0),
                    // The markdown view reads its body size from the theme: the mockups' 14.5 px (15 on phones).
                    child: Theme(
                      data: theme.copyWith(
                        textTheme: theme.textTheme.copyWith(
                          bodyLarge: (theme.textTheme.bodyLarge ?? const TextStyle()).merge(body),
                        ),
                      ),
                      child: MarkdownMessage(data: m.content, streaming: streaming),
                    ),
                  ),
                if (streaming)
                  Padding(
                    padding: const EdgeInsets.only(top: 2),
                    child: Align(
                      alignment: Alignment.centerLeft,
                      child: BlinkingCursor(color: context.design.accentText, width: 2),
                    ),
                  ),
                ?actions,
                ?footer,
              ],
            ),
          ),
        ],
      ),
    );
  }
}

/// The steps of one request, live while it runs: "Plan · 3 steps", then each step with a done / running / failed
/// mark. A request that ran no tool step shows only its stage ("Understanding your request…") as one quiet line.
class QuietPlanCard extends StatelessWidget {
  const QuietPlanCard({super.key, required this.progress, this.onDetails, this.live = false});
  final RequestProgress progress;
  final VoidCallback? onDetails;

  /// The request is still running: a stage line shows a spinner rather than a mark.
  final bool live;

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: progress,
      builder: (context, _) {
        final steps = [
          for (final e in progress.entries)
            if (e.taskId != null) e,
        ];
        if (steps.isEmpty) return _stageLine(context);
        return _card(context, steps);
      },
    );
  }

  Widget _stageLine(BuildContext context) {
    final p = context.pai;
    final failed = progress.failed;
    if (!live && !failed) return const SizedBox.shrink(); // a plain answer: nothing to show
    final color = failed ? p.red : p.muted;
    return Padding(
      padding: const EdgeInsets.only(top: 4),
      child: Semantics(
        liveRegion: true,
        child: Row(
          children: [
            SizedBox.square(
              dimension: 16,
              child: failed
                  ? PaiIcon(PaiGlyphs.error, size: 16, color: color)
                  : CircularProgressIndicator(strokeWidth: 2, color: context.design.accentText),
            ),
            const SizedBox(width: 10),
            Flexible(
              child: Text(
                progress.title,
                key: const Key('chat-stage'),
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(fontSize: 13.5, color: color),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _card(BuildContext context, List<ProgressEntry> steps) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    final hPad = phone ? 12.0 : 14.0;
    final n = steps.length;
    final nextUp = steps.where((e) => e.state == ProgressState.pending).firstOrNull;
    return Container(
      key: const Key('chat-plan'),
      decoration: BoxDecoration(
        color: phone ? d.raised : d.sunken,
        borderRadius: BorderRadius.circular(phone ? 14 : 12),
        border: Border.all(color: d.hairline),
      ),
      clipBehavior: Clip.antiAlias,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Container(
            // On phones the Details link is 32 px tall (its tap area), so the bar keeps the mockup's 36 px height.
            padding: EdgeInsets.symmetric(horizontal: hPad, vertical: onDetails != null && phone ? 2 : 10),
            decoration: BoxDecoration(
              border: Border(bottom: BorderSide(color: d.hairline)),
            ),
            child: Row(
              children: [
                Expanded(
                  child: Text(
                    'Plan · $n step${n == 1 ? '' : 's'}',
                    style: phone
                        ? TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: p.strong)
                        : TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: p.faint),
                  ),
                ),
                if (!phone && progress.deviceName != null)
                  Padding(
                    padding: EdgeInsets.only(left: 10, right: onDetails != null ? 10 : 0),
                    child: Text(
                      progress.deviceName!,
                      key: const Key('chat-plan-device'),
                      style: TextStyle(fontSize: 12, color: p.faint),
                    ),
                  ),
                if (onDetails != null) PaiLink('Details', onTap: onDetails, size: 12),
              ],
            ),
          ),
          for (final s in steps) _step(context, s, hPad, next: identical(s, nextUp)),
        ],
      ),
    );
  }

  /// "0.4 s", "12 s", "3 min": how long a finished step ran.
  static String durationLabel(Duration d) => progressDurationLabel(d);

  Widget _step(BuildContext context, ProgressEntry s, double hPad, {bool next = false}) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    final warn = p.amber;
    Widget disc(Color color, PaiGlyph glyph) => Container(
      width: 18,
      height: 18,
      decoration: BoxDecoration(color: color, shape: BoxShape.circle),
      alignment: Alignment.center,
      child: PaiIcon(glyph, size: 11, color: d.isDark ? d.base : Colors.white, strokeWidth: 3),
    );
    Widget ring(Color color, {double width = 1.5}) => Container(
      width: 18,
      height: 18,
      decoration: BoxDecoration(
        shape: BoxShape.circle,
        border: Border.all(color: color, width: width),
      ),
    );
    final Widget mark = switch (s.state) {
      ProgressState.ok => disc(p.green, PaiGlyphs.check),
      ProgressState.failed => disc(p.red, PaiGlyphs.close),
      ProgressState.running => SizedBox.square(
        dimension: 18,
        child: CircularProgressIndicator(strokeWidth: 2, color: d.accentText),
      ),
      ProgressState.waiting => ring(warn, width: 1.75),
      ProgressState.pending => ring(d.hairlineStrong),
    };
    // At the right: what the boards show for each state (a finished line: its time; on a phone also the device).
    final doneLabel = [
      if (phone && s.deviceName != null) s.deviceName!,
      if (s.duration != null) durationLabel(s.duration!),
    ].join(' · ');
    final (String? label, Color? labelColor, bool labelStrong) = switch (s.state) {
      ProgressState.running => ('Running', d.accentText, false),
      ProgressState.waiting => ('Needs you', warn, true),
      ProgressState.failed => ('Failed', p.red, true),
      ProgressState.ok => (doneLabel.isEmpty ? null : doneLabel, p.faint, false),
      ProgressState.pending => (phone && next ? 'Next' : null, p.faint, false),
    };
    final tint = switch (s.state) {
      ProgressState.failed => p.red.withValues(alpha: 0.08),
      ProgressState.waiting => warn.withValues(alpha: 0.09),
      _ => null,
    };
    return Container(
      key: s.taskId == null ? null : Key('chat-step-${s.taskId}'),
      color: tint,
      padding: EdgeInsets.symmetric(horizontal: hPad, vertical: 9),
      child: Row(
        children: [
          mark,
          const SizedBox(width: 10),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  s.text,
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    fontSize: 13.5,
                    height: 1.3,
                    fontWeight: s.state == ProgressState.running || s.state == ProgressState.waiting
                        ? FontWeight.w500
                        : FontWeight.w400,
                    color: s.state == ProgressState.pending ? p.muted : p.strong,
                  ),
                ),
                // What the step produced, like a coding agent's tool result line (server-built, never output text).
                if (s.state == ProgressState.ok && s.summary != null)
                  Padding(
                    padding: const EdgeInsets.only(top: 2),
                    child: Text(
                      '⎿ ${s.summary}',
                      key: Key('chat-step-result-${s.taskId}'),
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(fontSize: 12, height: 1.3, color: p.muted),
                    ),
                  ),
              ],
            ),
          ),
          if (label != null) ...[
            const SizedBox(width: 10),
            Text(
              label,
              style: TextStyle(
                fontSize: 12,
                fontWeight: labelStrong ? FontWeight.w600 : FontWeight.w400,
                color: labelColor,
              ),
            ),
          ],
        ],
      ),
    );
  }
}

/// The phone's composer: one rounded line with attach, the text, dictation and a round send button.
class QuietPhoneComposer extends StatelessWidget {
  const QuietPhoneComposer({
    super.key,
    required this.controller,
    this.focusNode,
    required this.onSend,
    required this.enabled,
    this.onAttach,
    this.onDictate,
    this.dictating = false,
    this.hint = 'Message PAI',
    this.onStop,
  });

  final TextEditingController controller;
  final FocusNode? focusNode;
  final VoidCallback? onSend;
  final bool enabled;
  final VoidCallback? onAttach;
  final VoidCallback? onDictate;
  final bool dictating;
  final String hint;

  /// Set while a reply is being written: the send button becomes Stop.
  final VoidCallback? onStop;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return Container(
      padding: const EdgeInsets.all(5),
      decoration: BoxDecoration(
        color: d.raised,
        borderRadius: BorderRadius.circular(24),
        border: Border.all(color: d.hairline),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.end,
        children: [
          if (onAttach != null)
            PaiIconButton(
              key: const Key('attach-file'),
              glyph: PaiGlyphs.plus,
              tooltip: 'Attach a file',
              onPressed: enabled ? onAttach : null,
              size: 44,
              iconSize: 20,
            )
          else
            const SizedBox(width: 12),
          Expanded(
            child: ConstrainedBox(
              constraints: const BoxConstraints(minHeight: 44),
              child: Center(
                child: TextField(
                  key: const Key('chat-input'),
                  controller: controller,
                  focusNode: focusNode,
                  enabled: enabled,
                  minLines: 1,
                  maxLines: 5,
                  textInputAction: TextInputAction.send,
                  onSubmitted: (_) => onSend?.call(),
                  style: TextStyle(fontSize: 16, height: 1.35, color: p.strong),
                  decoration: InputDecoration(
                    hintText: hint,
                    hintStyle: TextStyle(fontSize: 16, height: 1.35, color: p.faint),
                    filled: false,
                    isCollapsed: true,
                    contentPadding: const EdgeInsets.symmetric(vertical: 11),
                    border: InputBorder.none,
                    enabledBorder: InputBorder.none,
                    focusedBorder: InputBorder.none,
                    disabledBorder: InputBorder.none,
                  ),
                ),
              ),
            ),
          ),
          if (onDictate != null)
            PaiIconButton(
              key: const Key('dictate'),
              glyph: dictating ? PaiGlyphs.stop : PaiGlyphs.mic,
              tooltip: dictating ? 'Stop dictating' : 'Dictate',
              onPressed: enabled ? onDictate : null,
              size: 44,
              iconSize: 20,
            ),
          const SizedBox(width: 6),
          if (onStop != null)
            PaiStopButton(size: 44, onPressed: onStop!, accent: true)
          else
            PaiIconButton(
              key: const Key('chat-send'),
              glyph: PaiGlyphs.send,
              tooltip: 'Send',
              onPressed: onSend,
              size: 44,
              filled: true,
              iconSize: 18,
            ),
        ],
      ),
    );
  }
}

/// "412 KB", "1.2 MB", "820 B": a file size the way the mockups write it.
String fileSizeLabel(int bytes) {
  if (bytes < 1024) return '$bytes B';
  final kb = bytes / 1024;
  if (kb < 1024) return '${kb.round()} KB';
  final mb = kb / 1024;
  return mb < 10 ? '${mb.toStringAsFixed(1)} MB' : '${mb.round()} MB';
}

/// Badge text and colour of a file type ("PDF" in red, "DOC" in blue...), from its name.
(String, Color) fileBadge(String name) {
  final dot = name.lastIndexOf('.');
  final ext = dot < 0 ? '' : name.substring(dot + 1).toLowerCase();
  return switch (ext) {
    'pdf' => ('PDF', const Color(0xFFB91C1C)),
    'doc' || 'docx' => ('DOC', const Color(0xFF2563EB)),
    'xls' || 'xlsx' || 'csv' => ('XLS', const Color(0xFF16A34A)),
    'md' || 'txt' => ('TXT', PaiTileColors.grey),
    'json' || 'yaml' || 'yml' => ('{ }', PaiTileColors.grey),
    _ => (ext.isEmpty ? 'FILE' : ext.substring(0, ext.length.clamp(1, 3)).toUpperCase(), PaiTileColors.grey),
  };
}

/// The files going with the next message, inside the composer: type badge, name, size (or upload state) and remove.
class QuietAttachmentChips extends StatelessWidget {
  const QuietAttachmentChips({super.key, required this.items, required this.onRemove});
  final List<ChatAttachment> items;
  final ValueChanged<ChatAttachment> onRemove;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return Wrap(
      key: const Key('attachment-chips'),
      spacing: 6,
      runSpacing: 6,
      children: [
        for (final a in items)
          Container(
            key: Key('attachment-${a.localId}'),
            height: 34,
            padding: const EdgeInsets.only(left: 8, right: 4),
            decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(9)),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Builder(
                  builder: (context) {
                    final (label, color) = fileBadge(a.name);
                    return Container(
                      width: 22,
                      height: 22,
                      alignment: Alignment.center,
                      decoration: BoxDecoration(
                        color: a.failed ? p.red : color,
                        borderRadius: BorderRadius.circular(5),
                      ),
                      child: Text(
                        label,
                        style: const TextStyle(fontSize: 9, fontWeight: FontWeight.w700, color: Colors.white),
                      ),
                    );
                  },
                ),
                const SizedBox(width: 8),
                ConstrainedBox(
                  constraints: const BoxConstraints(maxWidth: 220),
                  child: Column(
                    mainAxisAlignment: MainAxisAlignment.center,
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        a.name,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: 12.5, height: 1.2, fontWeight: FontWeight.w600, color: p.strong),
                      ),
                      Text(
                        a.failed
                            ? a.error ?? 'Could not upload'
                            : a.uploading
                            ? 'Uploading…'
                            : fileSizeLabel(a.size),
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: 11, height: 1.2, color: a.failed ? p.red : p.muted),
                      ),
                    ],
                  ),
                ),
                const SizedBox(width: 2),
                PaiIconButton(
                  glyph: PaiGlyphs.close,
                  tooltip: 'Remove ${a.name}',
                  onPressed: () => onRemove(a),
                  size: 22,
                  iconSize: 13,
                ),
              ],
            ),
          ),
      ],
    );
  }
}

/// While files are dragged over the chat: a dashed accent frame with "Drop files to attach" (the ChatDrop board).
class QuietDropHint extends StatelessWidget {
  const QuietDropHint({super.key});

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return CustomPaint(
      key: const Key('drop-hint'),
      painter: _DashedFrame(color: d.accent, radius: 14),
      child: Container(
        decoration: BoxDecoration(
          color: Color.alphaBlend(d.accent.withValues(alpha: 0.10), d.base.withValues(alpha: 0.82)),
          borderRadius: BorderRadius.circular(14),
        ),
        alignment: Alignment.center,
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Container(
              width: 56,
              height: 56,
              decoration: BoxDecoration(
                color: d.accent,
                borderRadius: BorderRadius.circular(16),
                boxShadow: [
                  BoxShadow(color: d.accent.withValues(alpha: 0.35), blurRadius: 30, offset: const Offset(0, 10)),
                ],
              ),
              alignment: Alignment.center,
              child: PaiIcon(PaiGlyphs.upload, size: 28, color: d.onAccent, strokeWidth: 1.8),
            ),
            const SizedBox(height: 12),
            Text(
              'Drop files to attach',
              style: TextStyle(fontSize: 18, fontWeight: FontWeight.w600, color: d.accentText),
            ),
            const SizedBox(height: 12),
            Text(
              'Up to $kMaxChatAttachments files with a message · text, Word and PDF',
              style: TextStyle(fontSize: 13, color: p.muted),
            ),
          ],
        ),
      ),
    );
  }
}

class _DashedFrame extends CustomPainter {
  _DashedFrame({required this.color, required this.radius});
  final Color color;
  final double radius;

  @override
  void paint(Canvas canvas, Size size) {
    final paint = Paint()
      ..color = color
      ..style = PaintingStyle.stroke
      ..strokeWidth = 2;
    final path = Path()..addRRect(RRect.fromRectAndRadius(Offset.zero & size, Radius.circular(radius)).deflate(1));
    for (final metric in path.computeMetrics()) {
      for (var at = 0.0; at < metric.length; at += 10) {
        canvas.drawPath(metric.extractPath(at, at + 6), paint);
      }
    }
  }

  @override
  bool shouldRepaint(_DashedFrame old) => old.color != color || old.radius != radius;
}
