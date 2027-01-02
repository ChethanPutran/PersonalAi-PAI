import 'dart:async';

import 'package:flutter/material.dart';

import '../theme/theme.dart';
import '../widgets/pai/pai.dart';
import 'pai_notifications.dart';

/// The quiet look's Notifications page (design PAI-FE-011, boards Notifications / PhoneNotifications): New and
/// Earlier groups, each entry with an unread dot, a coloured tile, what happened, when, and (desktop) its action
/// button; "Mark all read" in the header. Desktop opens inside the Home tab (the sidebar stays); the phone's covers
/// the app, with "Home" to go back.
class QuietNotificationsPage extends StatelessWidget {
  const QuietNotificationsPage({super.key, required this.feed, required this.onOpen, this.backLabel = 'Home'});

  final PaiNotifications feed;

  /// Opens what a notification is about (Activity for requests, Devices for a device).
  final ValueChanged<PaiNotification> onOpen;
  final String backLabel;

  /// Shows the page: on the Home tab's stack on desktop, over the whole app on phones.
  static Future<void> open(BuildContext context, PaiNotifications feed, ValueChanged<PaiNotification> onOpen) {
    unawaited(feed.refresh()); // the server's feed may have entries no push brought (the app was closed)
    return Navigator.of(context, rootNavigator: paiIsPhone(context)).push(
      MaterialPageRoute<void>(
        builder: (_) => QuietNotificationsPage(feed: feed, onOpen: onOpen),
      ),
    );
  }

  static (PaiGlyph, Color) _tile(PaiNotification n) {
    final (glyph, color) = switch (n.kind) {
      PaiNotificationKind.approval => (PaiGlyphs.shieldAlert, PaiTileColors.amber),
      PaiNotificationKind.finished => (PaiGlyphs.activity, PaiTileColors.green),
      PaiNotificationKind.failed => (PaiGlyphs.error, PaiTileColors.red),
      PaiNotificationKind.deviceOffline => (PaiGlyphs.laptop, PaiTileColors.grey),
      PaiNotificationKind.deviceOnline => (PaiGlyphs.laptop, PaiTileColors.green),
      PaiNotificationKind.watch => (PaiGlyphs.eye, PaiTileColors.teal),
      PaiNotificationKind.agent => (PaiGlyphs.agents, PaiTileColors.purple),
      PaiNotificationKind.transfer => (PaiGlyphs.transfers, PaiTileColors.blue),
      PaiNotificationKind.schedule => (PaiGlyphs.clock, PaiTileColors.green),
      PaiNotificationKind.plugin => (PaiGlyphs.capabilities, PaiTileColors.red),
      PaiNotificationKind.suggestion => (PaiGlyphs.info, PaiTileColors.amber),
    };
    return (glyph, n.bad ? PaiTileColors.red : color);
  }

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);

    void open(PaiNotification n) {
      Navigator.of(context).maybePop();
      unawaited(feed.markRead(n));
      onOpen(n);
    }

    final back = Semantics(
      button: true,
      label: 'Back to $backLabel',
      excludeSemantics: true,
      child: InkWell(
        key: const Key('notifications-back'),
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
                backLabel,
                style: TextStyle(fontSize: phone ? 16 : 13, fontWeight: FontWeight.w500, color: d.accentText),
              ),
            ],
          ),
        ),
      ),
    );

    return ListenableBuilder(
      listenable: feed,
      builder: (context, _) {
        final items = feed.items;
        final fresh = items.where(feed.isNew).toList();
        final earlier = items.where((n) => !feed.isNew(n)).toList();
        final markAll = Semantics(
          button: true,
          enabled: fresh.isNotEmpty,
          child: InkWell(
            key: const Key('notifications-mark-all-read'),
            onTap: fresh.isEmpty ? null : feed.markAllRead,
            borderRadius: BorderRadius.circular(8),
            hoverColor: d.field,
            child: SizedBox(
              height: phone ? 44 : 30,
              child: Padding(
                padding: EdgeInsets.symmetric(horizontal: phone ? 0 : 10),
                child: Center(
                  widthFactor: 1,
                  child: Text(
                    'Mark all read',
                    style: TextStyle(
                      fontSize: phone ? 15 : 13,
                      fontWeight: phone ? FontWeight.w400 : FontWeight.w500,
                      color: phone ? d.accentText : p.muted,
                    ),
                  ),
                ),
              ),
            ),
          ),
        );

        Widget group(String title, List<PaiNotification> list, {required bool unread}) => Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Padding(
              padding: EdgeInsets.only(left: phone ? 16 : 4, bottom: 8),
              child: Semantics(
                header: true,
                child: Text(
                  title,
                  style: TextStyle(fontSize: 13, fontWeight: phone ? FontWeight.w500 : FontWeight.w600, color: p.muted),
                ),
              ),
            ),
            PaiGroup(
              background: d.raised,
              dividerIndent: phone ? 54 : 52,
              children: [
                for (final n in list) _NotificationRow(notification: n, unread: unread, onOpen: () => open(n)),
              ],
            ),
          ],
        );

        final content = <Widget>[
          if (items.isEmpty)
            Padding(
              key: const Key('notifications-empty'),
              padding: const EdgeInsets.symmetric(horizontal: 4),
              child: Text(
                'Nothing new. Approvals, finished requests and devices going offline show here.',
                style: TextStyle(fontSize: 14, color: p.muted),
              ),
            ),
          if (fresh.isNotEmpty) group('New', fresh, unread: true),
          if (earlier.isNotEmpty) group('Earlier', earlier, unread: false),
        ];

        return Scaffold(
          key: const Key('notifications-page'),
          backgroundColor: phone ? d.grouped : d.base,
          body: SafeArea(
            bottom: false,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (!phone)
                  Container(
                    height: 52,
                    padding: const EdgeInsets.only(left: 20, right: 20),
                    decoration: BoxDecoration(
                      border: Border(bottom: BorderSide(color: d.hairline)),
                    ),
                    child: Row(
                      children: [
                        if (Navigator.of(context).canPop()) ...[back, const SizedBox(width: 14)],
                        Expanded(
                          child: Semantics(
                            header: true,
                            child: Text(
                              'Notifications',
                              style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
                            ),
                          ),
                        ),
                        markAll,
                      ],
                    ),
                  ),
                Expanded(
                  child: ListView(
                    padding: phone
                        ? const EdgeInsets.fromLTRB(20, 32, 20, 28)
                        : const EdgeInsets.fromLTRB(40, 32, 40, 32),
                    children: [
                      if (phone) ...[
                        Align(
                          alignment: Alignment.centerLeft,
                          child: Transform.translate(offset: const Offset(-8, 0), child: back),
                        ),
                        Padding(
                          padding: const EdgeInsets.only(top: 8),
                          child: Row(
                            crossAxisAlignment: CrossAxisAlignment.baseline,
                            textBaseline: TextBaseline.alphabetic,
                            children: [
                              Expanded(
                                child: Semantics(
                                  header: true,
                                  child: Text(
                                    'Notifications',
                                    style: TextStyle(
                                      fontSize: 32,
                                      fontWeight: FontWeight.w700,
                                      letterSpacing: -0.9,
                                      color: p.strong,
                                    ),
                                  ),
                                ),
                              ),
                              markAll,
                            ],
                          ),
                        ),
                        const SizedBox(height: 16),
                      ],
                      Center(
                        child: ConstrainedBox(
                          constraints: BoxConstraints(maxWidth: phone ? double.infinity : 720),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.stretch,
                            children: [
                              for (var i = 0; i < content.length; i++) ...[
                                if (i > 0) SizedBox(height: phone ? 16 : 24),
                                content[i],
                              ],
                            ],
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
              ],
            ),
          ),
        );
      },
    );
  }
}

class _NotificationRow extends StatelessWidget {
  const _NotificationRow({required this.notification, required this.unread, required this.onOpen});
  final PaiNotification notification;
  final bool unread;
  final VoidCallback onOpen;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    final n = notification;
    final (glyph, color) = QuietNotificationsPage._tile(n);
    final row = Padding(
      padding: EdgeInsets.symmetric(horizontal: phone ? 14 : 16, vertical: 12),
      child: Row(
        children: [
          SizedBox(
            width: 8,
            height: 8,
            child: unread
                ? Semantics(
                    key: const Key('notification-unread'),
                    label: 'Unread',
                    child: DecoratedBox(
                      decoration: BoxDecoration(color: d.accent, shape: BoxShape.circle),
                    ),
                  )
                : null,
          ),
          SizedBox(width: phone ? 10 : 12),
          PaiTile(glyph, color: color, size: 32),
          SizedBox(width: phone ? 10 : 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  n.title,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    fontSize: phone ? 15 : 14.5,
                    height: 1.21,
                    fontWeight: FontWeight.w600,
                    color: p.strong,
                  ),
                ),
                const SizedBox(height: 2),
                Text(
                  n.subtitle,
                  maxLines: phone ? 2 : 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(fontSize: 13, height: 1.21, color: p.muted),
                ),
              ],
            ),
          ),
          const SizedBox(width: 12),
          Text(paiNotificationTime(n.at), style: TextStyle(fontSize: 12.5, color: p.muted)),
          if (!phone) ...[
            const SizedBox(width: 12),
            // The boards' action: the field tint with the label in the text colour, semibold.
            Material(
              color: d.field,
              borderRadius: BorderRadius.circular(8),
              child: InkWell(
                key: Key('notification-action-${n.id}'),
                onTap: onOpen,
                borderRadius: BorderRadius.circular(8),
                child: SizedBox(
                  height: 30,
                  child: Padding(
                    padding: const EdgeInsets.symmetric(horizontal: 12),
                    child: Center(
                      widthFactor: 1,
                      child: Text(
                        n.action,
                        style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: p.strong),
                      ),
                    ),
                  ),
                ),
              ),
            ),
          ],
        ],
      ),
    );
    return Semantics(
      button: phone,
      child: phone
          ? InkWell(
              key: Key('notification-${n.id}'),
              onTap: onOpen,
              child: ConstrainedBox(constraints: const BoxConstraints(minHeight: 64), child: row),
            )
          : KeyedSubtree(key: Key('notification-${n.id}'), child: row),
    );
  }
}

/// The bell (Home's toolbar on desktop, the phone's Home header): a small red dot while something is new.
class QuietBellButton extends StatelessWidget {
  const QuietBellButton({super.key, required this.feed, required this.onPressed, this.size = 32, this.iconSize = 18});

  final PaiNotifications feed;
  final VoidCallback onPressed;
  final double size;
  final double iconSize;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return ListenableBuilder(
      listenable: feed,
      builder: (context, _) {
        final unread = feed.unread;
        return Stack(
          clipBehavior: Clip.none,
          children: [
            PaiIconButton(
              key: const Key('home-notifications'),
              glyph: PaiGlyphs.bell,
              tooltip: unread == 0 ? 'Notifications' : 'Notifications, $unread new',
              onPressed: onPressed,
              size: size,
              iconSize: iconSize,
              round: size > 40,
            ),
            if (unread > 0)
              Positioned(
                right: size / 2 - 10,
                top: size / 2 - 10,
                child: IgnorePointer(
                  child: Container(
                    key: const Key('home-notifications-dot'),
                    width: 8,
                    height: 8,
                    decoration: BoxDecoration(
                      color: p.red,
                      shape: BoxShape.circle,
                      border: Border.all(color: d.base, width: 1.5),
                    ),
                  ),
                ),
              ),
          ],
        );
      },
    );
  }
}
