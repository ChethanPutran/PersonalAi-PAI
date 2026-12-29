import 'package:flutter/material.dart';

import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';
import '../search/pai_search.dart';
import 'pai_quiet_shell.dart';

class PaiDestination {
  const PaiDestination({
    required this.icon,
    required this.selectedIcon,
    required this.label,
    this.primaryOnPhone = true,
    this.group,
    this.glyph,
    this.tileColor,
    this.isAccount = false,
    this.badge,
    this.detail,
  });
  final IconData icon;
  final IconData selectedIcon;
  final String label;

  /// Line icon of the quiet look (falls back to [icon]) and its tile colour on the phone's More page.
  final PaiGlyph? glyph;
  final Color? tileColor;

  /// The account/settings destination: the quiet look reaches it from the account row (desktop) and the account
  /// card (phone More page) instead of listing it with the others.
  final bool isAccount;

  /// A count shown on the entry (pending approvals on Activity); `null` or 0 = none.
  final int? badge;

  /// A short status at the right of the entry on the phone's More page ("1 working").
  final String? detail;

  /// This destination with [text] as its status on the phone's More page ("1 working"); null or empty = none.
  PaiDestination withDetail(String? text) => PaiDestination(
    icon: icon,
    selectedIcon: selectedIcon,
    label: label,
    primaryOnPhone: primaryOnPhone,
    group: group,
    glyph: glyph,
    tileColor: tileColor,
    isAccount: isAccount,
    badge: badge,
    detail: text == null || text.isEmpty ? null : text,
  );

  /// This destination with [count] as its badge.
  PaiDestination withBadge(int? count) => PaiDestination(
    icon: icon,
    selectedIcon: selectedIcon,
    label: label,
    primaryOnPhone: primaryOnPhone,
    group: group,
    glyph: glyph,
    tileColor: tileColor,
    isAccount: isAccount,
    badge: count,
    detail: detail,
  );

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
    this.accountName,
    this.onHelp,
    this.search,
  });

  final List<PaiDestination> destinations;
  final int index;
  final ValueChanged<int> onSelect;
  final Widget body;
  final VoidCallback onSignOut;
  final bool animateBackground;

  /// The app-wide search the quiet sidebar's field opens (Ctrl/Cmd K); null = the field only narrows the sidebar.
  final PaiSearch? search;

  /// The signed-in person's name, for the account avatar's initials (quiet look); `null` = "You".
  final String? accountName;

  /// Opens Help (the phone's More page lists it under Support); `null` = not listed.
  final VoidCallback? onHelp;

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
      // System back goes to Home first; only Home leaves the app.
      return PopScope<Object?>(
        canPop: index == 0,
        onPopInvokedWithResult: (didPop, _) {
          if (!didPop) onSelect(0);
        },
        child: HudBackground(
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

  /// The quiet look (the reviewed mockups): a sidebar on desktop, an icon rail on tablets, a tab bar with a More
  /// page on phones. Same destinations, keys and callbacks as the HUD shell.
  Widget _quiet(BuildContext context, {required bool wide, required bool extended}) => PaiQuietShell(
    destinations: destinations,
    index: index,
    onSelect: onSelect,
    body: body,
    onSignOut: onSignOut,
    wide: wide,
    extended: extended,
    accountName: accountName,
    onHelp: onHelp,
    search: search,
  );

  /// The sheet behind the phone bar's "More" item: every destination the bar does not show, current one marked.
  Future<void> _openMore(BuildContext context, List<int> more) {
    return showModalBottomSheet<void>(
      context: context,
      showDragHandle: true,
      // Scrolls: with every tab the list is taller than the sheet on a phone.
      builder: (sheet) => SafeArea(
        child: ListView(
          key: const Key('more-sheet'),
          shrinkWrap: true,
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
