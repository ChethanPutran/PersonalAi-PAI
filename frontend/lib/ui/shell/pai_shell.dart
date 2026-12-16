import 'dart:ui' show ImageFilter;

import 'package:flutter/material.dart';

import '../theme/theme.dart';
import '../widgets/hud/hud.dart';

class PaiDestination {
  const PaiDestination({
    required this.icon,
    required this.selectedIcon,
    required this.label,
    this.primaryOnPhone = true,
    this.group,
  });
  final IconData icon;
  final IconData selectedIcon;
  final String label;

  /// Whether the phone's bottom bar shows this destination itself. The others sit behind a "More" item, so the bar
  /// keeps the 3 to 5 entries a Material navigation bar is meant for. The wide-screen rail always lists everything.
  final bool primaryOnPhone;

  /// Heading of the sidebar group this destination is listed under (quiet look, desktop); `null` = top group.
  final String? group;
}

/// Wordmark: a tiny reactor glyph + "PAI" in the display font.
class PaiBrandMark extends StatelessWidget {
  const PaiBrandMark({super.key, this.compact = false});
  final bool compact;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return Semantics(
      label: 'PAI',
      excludeSemantics: true,
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          SizedBox(
            width: compact ? 26 : 32,
            height: compact ? 26 : 32,
            child: const ArcReactorOrb(state: OrbState.idle, size: 32, animate: false),
          ),
          const SizedBox(width: 10),
          Text(
            'PAI',
            style: TextStyle(
              fontFamily: PaiFonts.display,
              fontSize: compact ? 16 : 19,
              fontWeight: FontWeight.w800,
              letterSpacing: 4,
              // Quiet: the wordmark in the text colour; the accent is kept for what is live.
              color: context.design.brackets ? scheme.primary : scheme.onSurface,
            ),
          ),
        ],
      ),
    );
  }
}

/// App frame: HUD backdrop + adaptive navigation.
///  * width < 720   : bottom NavigationBar with the [PaiDestination.primaryOnPhone] destinations and, when there are
///                    others, a "More" item that opens a sheet listing them
///  * width >= 720  : NavigationRail (brand on top, sign-out at the bottom) + content
///  * width >= 1100 : the rail is extended (labels beside the icons)
///  * content never grows past [PaiBreakpoints.contentMaxWidth]; it is centred on larger windows
class PaiShell extends StatelessWidget {
  const PaiShell({
    super.key,
    required this.destinations,
    required this.index,
    required this.onSelect,
    required this.body,
    required this.onSignOut,
    this.animateBackground = true,
  });

  final List<PaiDestination> destinations;
  final int index;
  final ValueChanged<int> onSelect;
  final Widget body;
  final VoidCallback onSignOut;
  final bool animateBackground;

  @override
  Widget build(BuildContext context) {
    final wide = PaiBreakpoints.isWide(context);
    final extended = PaiBreakpoints.isDesktop(context);
    if (!context.design.brackets) return _quiet(context, wide: wide, extended: extended);
    // ONE backdrop for all tabs; the screens keep their own title bars (each tab has its own
    // actions), so the shell adds only navigation. Sign-out lives in the rail on wide screens
    // and on the Settings tab on phones.
    if (!wide) {
      // Indices into [destinations] of what the bar shows, and of what More holds.
      final primary = [
        for (var i = 0; i < destinations.length; i++)
          if (destinations[i].primaryOnPhone) i,
      ];
      final more = [
        for (var i = 0; i < destinations.length; i++)
          if (!destinations[i].primaryOnPhone) i,
      ];
      final hasMore = more.isNotEmpty;
      // On a tab that lives in More, the More item is the highlighted one.
      final selected = primary.contains(index) ? primary.indexOf(index) : (hasMore ? primary.length : 0);
      return HudBackground(
        animate: animateBackground,
        child: HudBackdropScope(
          child: Scaffold(
            backgroundColor: Colors.transparent,
            body: SafeArea(bottom: false, child: body),
            bottomNavigationBar: DecoratedBox(
              decoration: BoxDecoration(
                border: Border(top: BorderSide(color: PaiColors.border)),
              ),
              child: NavigationBar(
                selectedIndex: selected,
                onDestinationSelected: (i) {
                  if (i < primary.length) {
                    onSelect(primary[i]);
                  } else {
                    _openMore(context, more);
                  }
                },
                labelBehavior: NavigationDestinationLabelBehavior.alwaysShow,
                destinations: [
                  for (final i in primary)
                    NavigationDestination(
                      icon: Icon(destinations[i].icon),
                      selectedIcon: Icon(destinations[i].selectedIcon),
                      label: destinations[i].label,
                    ),
                  if (hasMore)
                    const NavigationDestination(
                      key: Key('nav-more'),
                      icon: Icon(Icons.apps_outlined),
                      selectedIcon: Icon(Icons.apps),
                      label: 'More',
                    ),
                ],
              ),
            ),
          ),
        ),
      );
    }

    return HudBackground(
      animate: animateBackground,
      child: HudBackdropScope(
        child: Scaffold(
          backgroundColor: Colors.transparent,
          body: SafeArea(
            child: Row(
              children: [
                DecoratedBox(
                  decoration: BoxDecoration(
                    border: Border(right: BorderSide(color: PaiColors.border)),
                  ),
                  // A rail cannot scroll by itself: with many tabs on a short window it overflowed. It now scrolls
                  // when it does not fit and looks exactly as before when it does.
                  child: _ScrollableRail(
                    rail: NavigationRail(
                      selectedIndex: index,
                      onDestinationSelected: onSelect,
                      minWidth: 88,
                      extended: extended,
                      leading: const Padding(
                        padding: EdgeInsets.fromLTRB(0, 16, 0, 24),
                        child: SizedBox(
                          width: 56,
                          height: 56,
                          child: ArcReactorOrb(state: OrbState.idle, size: 56, animate: false),
                        ),
                      ),
                      trailing: Expanded(
                        child: Align(
                          alignment: Alignment.bottomCenter,
                          child: Padding(
                            padding: const EdgeInsets.only(bottom: 16),
                            child: HudIconButton(icon: Icons.logout_rounded, tooltip: 'Sign out', onPressed: onSignOut),
                          ),
                        ),
                      ),
                      destinations: [
                        for (final d in destinations)
                          NavigationRailDestination(
                            icon: Icon(d.icon),
                            selectedIcon: Icon(d.selectedIcon),
                            label: Text(d.label.toUpperCase()),
                            padding: const EdgeInsets.symmetric(vertical: 4),
                          ),
                      ],
                    ),
                  ),
                ),
                Expanded(
                  child: Align(
                    alignment: Alignment.topCenter,
                    child: ConstrainedBox(
                      key: const Key('shell-content'),
                      constraints: const BoxConstraints(maxWidth: PaiBreakpoints.contentMaxWidth),
                      child: body,
                    ),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  /// The quiet look: a glass bottom bar on phones; a rail on tablets; on desktop a sidebar with the wordmark,
  /// destinations grouped under quiet headings and an animated selection. Same destinations, keys and callbacks as
  /// the HUD shell.
  Widget _quiet(BuildContext context, {required bool wide, required bool extended}) {
    final design = context.design;
    if (!wide) {
      final primary = [
        for (var i = 0; i < destinations.length; i++)
          if (destinations[i].primaryOnPhone) i,
      ];
      final more = [
        for (var i = 0; i < destinations.length; i++)
          if (!destinations[i].primaryOnPhone) i,
      ];
      final hasMore = more.isNotEmpty;
      final selected = primary.contains(index) ? primary.indexOf(index) : (hasMore ? primary.length : 0);
      return HudBackground(
        animate: animateBackground,
        child: HudBackdropScope(
          child: Scaffold(
            backgroundColor: Colors.transparent,
            body: SafeArea(bottom: false, child: body),
            bottomNavigationBar: ClipRect(
              child: BackdropFilter(
                filter: ImageFilter.blur(sigmaX: design.glassBlur, sigmaY: design.glassBlur),
                child: DecoratedBox(
                  decoration: BoxDecoration(
                    border: Border(top: BorderSide(color: design.hairline)),
                  ),
                  child: NavigationBar(
                    selectedIndex: selected,
                    animationDuration: PaiMotion.standardDuration,
                    onDestinationSelected: (i) {
                      if (i < primary.length) {
                        onSelect(primary[i]);
                      } else {
                        _openMore(context, more);
                      }
                    },
                    labelBehavior: NavigationDestinationLabelBehavior.alwaysShow,
                    destinations: [
                      for (final i in primary)
                        NavigationDestination(
                          icon: Icon(destinations[i].icon),
                          selectedIcon: Icon(destinations[i].selectedIcon),
                          label: destinations[i].label,
                        ),
                      if (hasMore)
                        const NavigationDestination(
                          key: Key('nav-more'),
                          icon: Icon(Icons.apps_outlined),
                          selectedIcon: Icon(Icons.apps),
                          label: 'More',
                        ),
                    ],
                  ),
                ),
              ),
            ),
          ),
        ),
      );
    }

    final Widget navigation = _QuietSidebar(
      destinations: destinations,
      index: index,
      onSelect: onSelect,
      onSignOut: onSignOut,
      compact: !extended,
    );

    return HudBackground(
      animate: animateBackground,
      child: HudBackdropScope(
        child: Scaffold(
          backgroundColor: Colors.transparent,
          body: SafeArea(
            child: Row(
              children: [
                navigation,
                Expanded(
                  child: Align(
                    alignment: Alignment.topCenter,
                    child: ConstrainedBox(
                      key: const Key('shell-content'),
                      constraints: const BoxConstraints(maxWidth: PaiBreakpoints.contentMaxWidth),
                      child: body,
                    ),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  /// The sheet behind the phone bar's "More" item: every destination the bar does not show, current one marked.
  Future<void> _openMore(BuildContext context, List<int> more) {
    return showModalBottomSheet<void>(
      context: context,
      showDragHandle: true,
      builder: (sheet) => SafeArea(
        child: Column(
          key: const Key('more-sheet'),
          mainAxisSize: MainAxisSize.min,
          children: [
            for (final i in more)
              ListTile(
                key: Key('more-${destinations[i].label}'),
                leading: Icon(i == index ? destinations[i].selectedIcon : destinations[i].icon),
                title: Text(destinations[i].label),
                selected: i == index,
                onTap: () {
                  Navigator.of(sheet).pop();
                  onSelect(i);
                },
              ),
          ],
        ),
      ),
    );
  }
}

/// Sidebar of the quiet look: wordmark, destinations grouped under quiet headings (in the order the groups first
/// appear), an animated selection pill, sign-out at the bottom. [compact] (tablets) shows icons only, with tooltips
/// and thin dividers between groups. It scrolls, so any number of destinations fits any height.
class _QuietSidebar extends StatelessWidget {
  const _QuietSidebar({
    required this.destinations,
    required this.index,
    required this.onSelect,
    required this.onSignOut,
    this.compact = false,
  });

  final List<PaiDestination> destinations;
  final int index;
  final ValueChanged<int> onSelect;
  final VoidCallback onSignOut;
  final bool compact;

  static const double width = 232;
  static const double compactWidth = 76;

  @override
  Widget build(BuildContext context) {
    final design = context.design;
    // Destination indices per group, groups in order of first appearance; the top (null) group always first.
    final groups = <String?, List<int>>{null: []};
    for (var i = 0; i < destinations.length; i++) {
      groups.putIfAbsent(destinations[i].group, () => []).add(i);
    }
    final side = compact ? PaiSpacing.sm + 2 : PaiSpacing.md;
    return Container(
      key: const Key('quiet-sidebar'),
      width: compact ? compactWidth : width,
      decoration: BoxDecoration(
        color: design.base,
        border: Border(right: BorderSide(color: design.hairline)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Padding(
            padding: compact
                ? const EdgeInsets.fromLTRB(0, PaiSpacing.lg, 0, PaiSpacing.md)
                : const EdgeInsets.fromLTRB(PaiSpacing.lg + 4, PaiSpacing.xl, PaiSpacing.lg, PaiSpacing.lg),
            child: compact
                ? const Center(
                    child: SizedBox(
                      width: 36,
                      height: 36,
                      child: ArcReactorOrb(state: OrbState.idle, size: 36, animate: false),
                    ),
                  )
                : const Align(alignment: Alignment.centerLeft, child: PaiBrandMark(compact: true)),
          ),
          Expanded(
            child: ListView(
              padding: EdgeInsets.symmetric(horizontal: side),
              children: [
                for (final entry in groups.entries)
                  if (entry.value.isNotEmpty) ...[
                    if (entry.key != null && compact)
                      const Padding(
                        padding: EdgeInsets.symmetric(vertical: PaiSpacing.sm),
                        child: Divider(),
                      ),
                    if (entry.key != null && !compact)
                      Padding(
                        padding: const EdgeInsets.fromLTRB(PaiSpacing.md, PaiSpacing.lg, PaiSpacing.md, PaiSpacing.xs),
                        child: Text(
                          entry.key!,
                          style: Theme.of(context).textTheme.labelSmall?.copyWith(color: context.pai.faint),
                        ),
                      ),
                    for (final i in entry.value)
                      _SidebarItem(
                        destination: destinations[i],
                        selected: i == index,
                        compact: compact,
                        onTap: () => onSelect(i),
                      ),
                  ],
              ],
            ),
          ),
          Padding(
            padding: EdgeInsets.all(side),
            child: _SidebarItem(
              destination: const PaiDestination(
                icon: Icons.logout_rounded,
                selectedIcon: Icons.logout_rounded,
                label: 'Sign out',
              ),
              selected: false,
              compact: compact,
              onTap: onSignOut,
            ),
          ),
        ],
      ),
    );
  }
}

/// One sidebar row: icon and label (icon and tooltip when [compact]), a tinted pill when selected (animated), a
/// hover tint otherwise.
class _SidebarItem extends StatelessWidget {
  const _SidebarItem({required this.destination, required this.selected, required this.onTap, this.compact = false});
  final PaiDestination destination;
  final bool selected;
  final VoidCallback onTap;
  final bool compact;

  @override
  Widget build(BuildContext context) {
    final design = context.design;
    final scheme = Theme.of(context).colorScheme;
    final fg = selected ? scheme.onSurface : context.pai.muted;
    final icon = Icon(
      selected ? destination.selectedIcon : destination.icon,
      size: 20,
      color: selected ? design.accent : fg,
    );
    final Widget content = compact
        ? Tooltip(
            message: destination.label,
            child: Center(child: icon),
          )
        : Padding(
            padding: const EdgeInsets.symmetric(horizontal: PaiSpacing.md),
            child: Row(
              children: [
                icon,
                const SizedBox(width: PaiSpacing.md),
                Expanded(
                  child: Text(
                    destination.label,
                    overflow: TextOverflow.ellipsis,
                    style: Theme.of(context).textTheme.labelLarge?.copyWith(
                      color: fg,
                      fontWeight: selected ? FontWeight.w600 : FontWeight.w500,
                    ),
                  ),
                ),
              ],
            ),
          );
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 1),
      child: Semantics(
        selected: selected,
        button: true,
        label: compact ? destination.label : null,
        child: AnimatedContainer(
          duration: PaiMotion.durationOf(context, PaiMotion.quick),
          curve: PaiMotion.standard,
          decoration: BoxDecoration(
            color: selected ? scheme.primaryContainer : Colors.transparent,
            borderRadius: design.controlBorderRadius,
          ),
          child: Material(
            type: MaterialType.transparency,
            child: InkWell(
              borderRadius: design.controlBorderRadius,
              onTap: onTap,
              child: SizedBox(height: compact ? kMinTouch : 44, child: content),
            ),
          ),
        ),
      ),
    );
  }
}

/// Lets a [NavigationRail] scroll when the window is shorter than its destinations, keeping its normal layout
/// (trailing item at the bottom) when everything fits.
class _ScrollableRail extends StatelessWidget {
  const _ScrollableRail({required this.rail});
  final NavigationRail rail;

  @override
  Widget build(BuildContext context) {
    return LayoutBuilder(
      builder: (context, box) => SingleChildScrollView(
        child: ConstrainedBox(
          constraints: BoxConstraints(minHeight: box.maxHeight),
          child: IntrinsicHeight(child: rail),
        ),
      ),
    );
  }
}
