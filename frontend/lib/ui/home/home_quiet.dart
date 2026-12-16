import 'package:flutter/material.dart';

import '../../home/home_overview.dart';
import '../../models/device.dart';
import '../../tasks/task.dart';
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';

/// The pieces of the quiet look's Home (design PAI-FE-011, the reviewed mockups): the greeting, suggestion cards,
/// "Running now" and "Devices". All data comes from [HomeOverview]; nothing here starts a task by itself.

/// "Good morning" / "Good afternoon" / "Good evening" for [now].
String homeGreeting(DateTime now) {
  final h = now.hour;
  if (h >= 5 && h < 12) return 'Good morning';
  if (h >= 12 && h < 17) return 'Good afternoon';
  return 'Good evening';
}

/// The line under the greeting, from what is running, what waits for the user and which devices are up:
/// "Three tasks are running and one needs you. Two of your three devices are online." ([short] on phones:
/// "3 running, 1 needs you").
String homeSummary(HomeOverview overview, {bool short = false}) {
  final active = overview.activeTasks;
  final waiting = active.where((t) => t.confirmation != null).length;
  final running = active.length - waiting;
  final devices = overview.devices;
  final online = devices.where((d) => d.connected || d.isCurrent).length;
  if (short) {
    if (active.isEmpty) return 'Nothing running';
    return waiting == 0 ? '$running running' : '$running running, $waiting needs you';
  }
  final parts = <String>[];
  if (active.isEmpty) {
    parts.add('Nothing is running.');
  } else {
    final r = '${_capital(_words(running))} ${running == 1 ? 'task is' : 'tasks are'} running';
    parts.add(waiting == 0 ? '$r.' : '$r and ${_words(waiting)} ${waiting == 1 ? 'needs' : 'need'} you.');
  }
  if (devices.isNotEmpty) {
    parts.add(
      online == devices.length
          ? (devices.length == 1
                ? 'Your device is online.'
                : 'All ${_words(devices.length)} of your devices are online.')
          : '${_capital(_words(online))} of your ${_words(devices.length)} devices ${online == 1 ? 'is' : 'are'} online.',
    );
  }
  return parts.join(' ');
}

String _words(int n) =>
    const ['no', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten'].elementAtOrNull(n) ??
    '$n';
String _capital(String s) => s.isEmpty ? s : s[0].toUpperCase() + s.substring(1);

/// A suggestion on Home: tapping it fills the request box with [prompt]; it is never sent by itself.
class HomeSuggestion {
  const HomeSuggestion(this.title, this.subtitle, this.prompt, this.glyph, this.color, {this.phoneTitle});
  final String title;
  final String subtitle;
  final String prompt;
  final PaiGlyph glyph;
  final Color color;

  /// The phone card's single line (it has no subtitle); default [title].
  final String? phoneTitle;
}

/// The mockups' four suggestions (the phone shows the first three).
const kHomeSuggestions = [
  HomeSuggestion(
    'Find a file',
    'On any of your devices',
    'Find the file named ',
    PaiGlyphs.folder,
    PaiTileColors.blue,
    phoneTitle: 'Find a file on any device',
  ),
  HomeSuggestion(
    'Summarize a document',
    'PDF, Word or a sheet',
    'Summarize the document ',
    PaiGlyphs.note,
    PaiTileColors.orange,
  ),
  HomeSuggestion('Watch a long job', 'Hear when it ends', 'Tell me when the job ', PaiGlyphs.eye, PaiTileColors.teal),
  HomeSuggestion('Plan a route', 'Directions and times', 'How do I get from ', PaiGlyphs.pin, PaiTileColors.pink),
];

/// Suggestion cards: four in a row on wide screens (tile, title, subtitle), a scrolling line of three on phones.
class HomeSuggestionCards extends StatelessWidget {
  const HomeSuggestionCards({super.key, required this.onUse, this.suggestions = kHomeSuggestions});
  final ValueChanged<String> onUse;
  final List<HomeSuggestion> suggestions;

  @override
  Widget build(BuildContext context) {
    if (paiIsPhone(context)) {
      return SizedBox(
        height: 108,
        child: ListView.separated(
          scrollDirection: Axis.horizontal,
          clipBehavior: Clip.none,
          itemCount: suggestions.length.clamp(0, 3),
          separatorBuilder: (_, _) => const SizedBox(width: 10),
          itemBuilder: (_, i) => SizedBox(width: 148, child: _card(context, suggestions[i], phone: true)),
        ),
      );
    }
    return Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        for (var i = 0; i < suggestions.length; i++) ...[
          if (i > 0) const SizedBox(width: 12),
          Expanded(child: _card(context, suggestions[i], phone: false)),
        ],
      ],
    );
  }

  Widget _card(BuildContext context, HomeSuggestion s, {required bool phone}) {
    final d = context.design;
    final p = context.pai;
    return PressScale(
      child: Material(
        color: d.raised,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(phone ? 14 : 12),
          side: BorderSide(color: d.hairline),
        ),
        clipBehavior: Clip.antiAlias,
        child: InkWell(
          key: Key('suggestion-${s.title}'),
          onTap: () => onUse(s.prompt),
          child: Padding(
            padding: const EdgeInsets.all(14),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                PaiTile(s.glyph, color: s.color),
                const SizedBox(height: 10),
                Text(
                  phone ? (s.phoneTitle ?? s.title) : s.title,
                  maxLines: 2,
                  style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600, height: 1.3, color: p.strong),
                ),
                if (!phone) ...[
                  const SizedBox(height: 2),
                  Text(s.subtitle, maxLines: 1, style: TextStyle(fontSize: 13, color: p.muted)),
                ],
              ],
            ),
          ),
        ),
      ),
    );
  }
}

/// Glyph and tile colour for a task, from its capability family.
(PaiGlyph, Color) taskTile(Task task) {
  final c = (task.capability ?? task.type).toLowerCase();
  if (task.confirmation != null) return (PaiGlyphs.shieldAlert, PaiTileColors.amber);
  if (c.startsWith('camera') || c.contains('photo')) return (PaiGlyphs.camera, PaiTileColors.orange);
  if (c.startsWith('audio') || c.startsWith('voice') || c.contains('record'))
    return (PaiGlyphs.mic, PaiTileColors.purple);
  if (c.startsWith('transfer') || c.contains('sync')) return (PaiGlyphs.sync, PaiTileColors.blue);
  if (c.contains('search') || c.contains('find') || c.contains('grep')) {
    if (c.startsWith('web') || c.startsWith('research')) return (PaiGlyphs.search, PaiTileColors.blue);
    return (PaiGlyphs.search, PaiTileColors.grey);
  }
  if (c.startsWith('files') || c.startsWith('file')) return (PaiGlyphs.folder, PaiTileColors.blue);
  if (c.startsWith('notes')) return (PaiGlyphs.note, const Color(0xFFCA8A04));
  if (c.startsWith('document')) return (PaiGlyphs.file, PaiTileColors.teal);
  if (c.startsWith('web') || c.startsWith('research')) return (PaiGlyphs.search, PaiTileColors.blue);
  if (c.startsWith('maps')) return (PaiGlyphs.pin, PaiTileColors.pink);
  if (c.startsWith('shell') || c.startsWith('process') || c.startsWith('docker')) {
    return (PaiGlyphs.terminal, PaiTileColors.grey);
  }
  if (c.startsWith('agent')) return (PaiGlyphs.agents, PaiTileColors.purple);
  if (c.startsWith('watch')) return (PaiGlyphs.eye, PaiTileColors.teal);
  return (PaiGlyphs.activity, PaiTileColors.blue);
}

/// "Running now": the active tasks, the ones waiting for the user first (tinted, with Review), then running,
/// paused, queued. Rows open the Activity tab.
class HomeRunningNow extends StatelessWidget {
  const HomeRunningNow({
    super.key,
    required this.overview,
    required this.onOpenTasks,
    this.limit = 4,
    this.compact = false,
    this.excludeId,
  });
  final HomeOverview overview;
  final VoidCallback onOpenTasks;
  final int limit;

  /// The phone rows: the state as the subtitle (coloured) and the device at the right.
  final bool compact;

  /// A task already shown elsewhere (the phone's "needs you" card), left out of the list.
  final String? excludeId;

  int _rank(Task t) {
    if (t.confirmation != null) return 0;
    return switch (t.status) {
      TaskStatus.running || TaskStatus.retrying => 1,
      TaskStatus.paused => 2,
      _ => 3,
    };
  }

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    final tasks = [...overview.activeTasks.where((t) => t.id != excludeId)]
      ..sort((a, b) => _rank(a).compareTo(_rank(b)));
    final shown = tasks.take(limit).toList();
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        PaiSectionHeader('Running now', action: 'See all', onAction: onOpenTasks),
        const SizedBox(height: 10),
        if (overview.tasksError != null)
          PaiGroup(
            children: [
              PaiRow(
                title: 'Could not load what is running',
                subtitle: overview.tasksError,
                leading: const PaiTile(PaiGlyphs.error, color: PaiTileColors.red),
                chevron: false,
              ),
            ],
          )
        else if (shown.isEmpty)
          PaiGroup(
            children: [
              PaiRow(
                title: 'Nothing running',
                subtitle: 'Ask PAI to do something and it shows here.',
                leading: const PaiTile(PaiGlyphs.activity, color: PaiTileColors.grey),
                chevron: false,
              ),
            ],
          )
        else
          PaiGroup(
            children: [
              for (final t in shown)
                Builder(
                  builder: (context) {
                    final (glyph, color) = taskTile(t);
                    final device = overview.deviceName(t.deviceId);
                    final waiting = t.confirmation != null;
                    final state = waiting
                        ? 'waiting for your approval'
                        : switch (t.status) {
                            TaskStatus.running => 'running',
                            TaskStatus.retrying => 'retrying soon',
                            TaskStatus.paused => 'paused',
                            TaskStatus.queued => 'queued',
                            _ => 'starting',
                          };
                    final step = overview.stepOf(t);
                    final progress = overview.requestProgress(t);
                    final after = t.status == TaskStatus.queued ? overview.waitsFor(t) : null;
                    final running = t.status == TaskStatus.running && !waiting;
                    // "step 2 of 3" while a step of a longer request runs; "starts after …" for a step that waits.
                    final detail = running && step != null
                        ? 'step ${step.$1} of ${step.$2}'
                        : after != null
                        ? 'starts after ${after.title}'
                        : state;
                    final Widget trailing = waiting
                        ? PaiPillButton(label: 'Review', onPressed: onOpenTasks, height: 28)
                        : running && progress != null
                        ? PaiMiniProgress(value: progress)
                        : switch (t.status) {
                            TaskStatus.paused => PaiStatus('Paused', color: p.amber),
                            TaskStatus.retrying => PaiStatus('Retrying', color: p.amber),
                            TaskStatus.queued => PaiStatus('Queued', color: p.muted),
                            _ => PaiStatus('Running', color: context.design.accentText),
                          };
                    if (compact) {
                      final (label, labelColor) = waiting
                          ? ('Waiting for your approval', p.amber)
                          : switch (t.status) {
                              TaskStatus.paused => ('Paused', p.amber),
                              TaskStatus.retrying => ('Retrying soon', p.amber),
                              TaskStatus.queued => ('Queued', p.muted),
                              _ => ('Running', context.design.accentText),
                            };
                      final bar = running && progress != null;
                      if (bar) {
                        // The board's progress row: the device on the title line, the bar across, no chevron.
                        return Semantics(
                          button: true,
                          child: Material(
                            color: Colors.transparent,
                            child: InkWell(
                              key: Key('home-task-${t.id}'),
                              onTap: onOpenTasks,
                              hoverColor: context.design.field,
                              child: Padding(
                                padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
                                child: Row(
                                  children: [
                                    PaiTile(glyph, color: color),
                                    const SizedBox(width: 12),
                                    Expanded(
                                      child: Column(
                                        crossAxisAlignment: CrossAxisAlignment.start,
                                        children: [
                                          Row(
                                            children: [
                                              Expanded(
                                                child: Text(
                                                  t.title,
                                                  maxLines: 1,
                                                  overflow: TextOverflow.ellipsis,
                                                  style: TextStyle(
                                                    fontSize: 15,
                                                    height: 1.21,
                                                    fontWeight: FontWeight.w500,
                                                    color: p.strong,
                                                  ),
                                                ),
                                              ),
                                              if (device != null)
                                                Text(device, style: TextStyle(fontSize: 13, color: p.muted)),
                                            ],
                                          ),
                                          const SizedBox(height: 6),
                                          PaiMiniProgress(value: progress, width: double.infinity),
                                        ],
                                      ),
                                    ),
                                  ],
                                ),
                              ),
                            ),
                          ),
                        );
                      }
                      return PaiRow(
                        key: Key('home-task-${t.id}'),
                        title: t.title,
                        subtitle: bar ? null : label,
                        subtitleColor: labelColor,
                        below: bar ? PaiMiniProgress(value: progress, width: double.infinity) : null,
                        leading: PaiTile(glyph, color: color),
                        tint: waiting ? p.amber : null,
                        strong: waiting,
                        onTap: onOpenTasks,
                      );
                    }
                    return PaiRow(
                      key: Key('home-task-${t.id}'),
                      title: t.title,
                      subtitle: device == null ? _capital(detail) : '$device · $detail',
                      leading: PaiTile(glyph, color: color),
                      trailing: trailing,
                      tint: waiting ? p.amber : null,
                      strong: waiting,
                      chevron: !waiting,
                      onTap: onOpenTasks,
                    );
                  },
                ),
            ],
          ),
      ],
    );
  }
}

/// Glyph and tile colour for a device, from its platform and type.
(PaiGlyph, Color) deviceTile(DeviceInfo d) {
  final platform = d.platform.toLowerCase();
  if (d.deviceType == 'server' || d.deviceType == 'cloud') return (PaiGlyphs.server, PaiTileColors.grey);
  if (platform == 'android' || platform == 'ios') return (PaiGlyphs.phone, PaiTileColors.green);
  return (PaiGlyphs.laptop, PaiTileColors.blue);
}

/// "Devices": each device with what runs on it and whether it is online. Rows open the Devices tab.
class HomeDevicesList extends StatelessWidget {
  const HomeDevicesList({super.key, required this.overview, required this.onOpenDevices});
  final HomeOverview overview;
  final VoidCallback onOpenDevices;

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    final devices = overview.devices;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        PaiSectionHeader('Devices', action: 'Manage', onAction: onOpenDevices),
        const SizedBox(height: 10),
        PaiGroup(
          children: [
            if (devices.isEmpty)
              PaiRow(
                title: 'No devices yet',
                subtitle: 'Sign in to PAI on a computer or phone to add it.',
                leading: const PaiTile(PaiGlyphs.laptop, color: PaiTileColors.grey),
                onTap: onOpenDevices,
              ),
            for (final d in devices)
              Builder(
                builder: (context) {
                  final (glyph, color) = deviceTile(d);
                  final online = d.connected || d.isCurrent;
                  final running = overview.activeTasksOn(d.id).length;
                  final work = running == 0 ? 'Idle' : '$running running';
                  final subtitle = d.isCurrent
                      ? 'This device · ${work.toLowerCase()}'
                      : online
                      ? work
                      : 'Seen ${d.lastSeenLabel}';
                  return PaiRow(
                    key: Key('home-device-${d.id}'),
                    title: d.name,
                    subtitle: subtitle,
                    leading: PaiTile(glyph, color: color),
                    trailing: online
                        ? PaiStatus('Online', color: p.green, dot: true)
                        : PaiStatus('Offline', color: p.muted),
                    chevron: false,
                    onTap: onOpenDevices,
                  );
                },
              ),
          ],
        ),
      ],
    );
  }
}

/// The phone's "needs you" card: the first task waiting for approval, with Review.
class HomeNeedsYouCard extends StatelessWidget {
  const HomeNeedsYouCard({super.key, required this.task, required this.deviceName, required this.onReview});
  final Task task;
  final String? deviceName;
  final VoidCallback onReview;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final warn = p.amber;
    return Material(
      color: Color.alphaBlend(warn.withValues(alpha: 0.11), d.raised),
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(14),
        side: BorderSide(color: warn.withValues(alpha: 0.3)),
      ),
      clipBehavior: Clip.antiAlias,
      child: InkWell(
        key: const Key('home-needs-you'),
        onTap: onReview,
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
          child: Row(
            children: [
              const PaiTile(PaiGlyphs.shieldAlert, color: PaiTileColors.amber),
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      '${task.title}?',
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(fontSize: 14.5, fontWeight: FontWeight.w600, color: p.strong),
                    ),
                    Text(
                      deviceName == null ? 'Waiting for you' : '$deviceName is waiting for you',
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(fontSize: 13, color: p.muted),
                    ),
                  ],
                ),
              ),
              const SizedBox(width: 12),
              PaiPillButton(label: 'Review', onPressed: onReview, height: 30),
            ],
          ),
        ),
      ),
    );
  }
}

/// The Home header's bell (desktop): a red dot while something needs the user; it opens what needs you and what
/// finished in the last day. Built from the tasks Home already loads; there is no separate notification history.
class HomeNotificationsButton extends StatelessWidget {
  const HomeNotificationsButton({super.key, required this.overview, required this.onOpenTasks});
  final HomeOverview overview;
  final VoidCallback onOpenTasks;

  static String _hm(DateTime t) {
    final l = t.toLocal();
    return '${l.hour.toString().padLeft(2, '0')}:${l.minute.toString().padLeft(2, '0')}';
  }

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return ListenableBuilder(
      listenable: overview,
      builder: (context, _) {
        final waiting = overview.activeTasks.where((t) => t.confirmation != null).toList();
        final finished = overview.recentlyFinished();
        Widget section(String title) => Padding(
          padding: const EdgeInsets.fromLTRB(14, 10, 14, 4),
          child: Text(
            title,
            style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600, color: p.faint),
          ),
        );
        return MenuAnchor(
          alignmentOffset: const Offset(-280, 6),
          menuChildren: [
            SizedBox(
              key: const Key('home-notifications-panel'),
              width: 320,
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  if (waiting.isEmpty && finished.isEmpty)
                    Padding(
                      padding: const EdgeInsets.all(14),
                      child: Text(
                        'Nothing new. Approvals and finished requests show here.',
                        style: TextStyle(fontSize: 13, color: p.muted),
                      ),
                    ),
                  if (waiting.isNotEmpty) section('Needs you'),
                  for (final t in waiting)
                    PaiRow(
                      title: t.title,
                      subtitle: '${overview.deviceName(t.deviceId) ?? 'A device'} · waiting for your approval',
                      leading: const PaiTile(PaiGlyphs.shieldAlert, color: PaiTileColors.amber),
                      tint: p.amber,
                      strong: true,
                      onTap: onOpenTasks,
                    ),
                  if (finished.isNotEmpty) section('Today'),
                  for (final t in finished)
                    PaiRow(
                      title: t.title,
                      subtitle: switch (t.status) {
                        TaskStatus.failed => 'Failed · ${_hm(t.completedAt ?? t.createdAt)}',
                        TaskStatus.cancelled => 'Cancelled · ${_hm(t.completedAt ?? t.createdAt)}',
                        _ => 'Done · ${_hm(t.completedAt ?? t.createdAt)}',
                      },
                      leading: t.status == TaskStatus.completed
                          ? const PaiTile(PaiGlyphs.check, color: PaiTileColors.green)
                          : const PaiTile(PaiGlyphs.error, color: PaiTileColors.red),
                      onTap: onOpenTasks,
                    ),
                  Padding(
                    padding: const EdgeInsets.fromLTRB(10, 6, 10, 8),
                    child: Align(
                      alignment: Alignment.centerLeft,
                      child: PaiLink('Open Activity', onTap: onOpenTasks),
                    ),
                  ),
                ],
              ),
            ),
          ],
          builder: (context, controller, _) => Stack(
            clipBehavior: Clip.none,
            children: [
              PaiIconButton(
                key: const Key('home-notifications'),
                glyph: PaiGlyphs.bell,
                tooltip: waiting.isEmpty ? 'Notifications' : 'Notifications, ${waiting.length} waiting for you',
                onPressed: () => controller.isOpen ? controller.close() : controller.open(),
                round: false,
              ),
              if (waiting.isNotEmpty)
                Positioned(
                  right: 6,
                  top: 6,
                  child: IgnorePointer(
                    child: Container(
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
          ),
        );
      },
    );
  }
}
