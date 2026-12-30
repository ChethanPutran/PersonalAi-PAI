import 'dart:ui' show ImageFilter;

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../auth/sign_out_dialog.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';
import '../search/pai_search.dart';
import '../search/quiet_search.dart';
import 'pai_shell.dart';
import 'tab_navigator.dart';

/// The quiet look's app frame, as in the reviewed mockups (design PAI-FE-011):
///  * desktop (>= 1100 px): a 240 px sidebar with the PAI mark, a search field (Ctrl/Cmd K) that opens the app-wide
///    [search] over the content area (or, without one, narrows the list),
///    the destinations grouped under quiet headings, and the account row at the bottom (Settings, Sign out);
///  * tablet (720 to 1100 px): the same sidebar as a 68 px icon rail with tooltips;
///  * phone (< 720 px): a translucent tab bar with the primary destinations and More, which opens a page listing the
///    rest in groups, with the account card on top.
/// The selected destination, keys and callbacks are the same as the HUD shell's.
class PaiQuietShell extends StatefulWidget {
  const PaiQuietShell({
    super.key,
    required this.destinations,
    required this.index,
    required this.onSelect,
    required this.body,
    required this.onSignOut,
    required this.wide,
    required this.extended,
    this.accountName,
    this.onHelp,
    this.search,
  });

  /// The app-wide search; null = the sidebar field narrows the destinations instead.
  final PaiSearch? search;

  final List<PaiDestination> destinations;
  final int index;
  final ValueChanged<int> onSelect;
  final Widget body;
  final VoidCallback onSignOut;
  final bool wide;
  final bool extended;
  final String? accountName;
  final VoidCallback? onHelp;

  @override
  State<PaiQuietShell> createState() => _PaiQuietShellState();
}

/// Initials of [name] for an avatar ("Sam Rivera" -> "SR", "sam.rivera@example.com" -> "SR"); "YO" (you) when there
/// is no name. An e-mail address counts by the part before the @, split at dots, dashes and underscores.
String paiInitials(String? name) {
  var n = (name ?? '').trim();
  final at = n.indexOf('@');
  if (at >= 0) n = n.substring(0, at).replaceAll(RegExp(r'[._-]+'), ' ');
  final words = n.split(RegExp(r'\s+')).where((w) => w.isNotEmpty).toList();
  if (words.isEmpty) return 'YO';
  if (words.length == 1) return words.first.substring(0, words.first.length.clamp(1, 2)).toUpperCase();
  return (words.first[0] + words.last[0]).toUpperCase();
}

class _PaiQuietShellState extends State<PaiQuietShell> {
  /// Phone: the More page is showing instead of the selected tab's body.
  bool _moreOpen = false;

  /// Phone: how far the More page was scrolled, so it opens again where the person left it, not at the top.
  double _moreOffset = 0;

  /// Desktop: the search is drawn over the content area.
  bool _searchOpen = false;

  final _tabStack = PaiTabStack();

  bool get _isApple => defaultTargetPlatform == TargetPlatform.macOS || defaultTargetPlatform == TargetPlatform.iOS;

  @override
  void initState() {
    super.initState();
    HardwareKeyboard.instance.addHandler(_onKey);
  }

  @override
  void dispose() {
    HardwareKeyboard.instance.removeHandler(_onKey);
    super.dispose();
  }

  /// Ctrl/Cmd K anywhere in the window opens the search (desktop, with a search).
  bool _onKey(KeyEvent e) {
    if (e is! KeyDownEvent || e.logicalKey != LogicalKeyboardKey.keyK) return false;
    if (!widget.wide || widget.search == null || !mounted) return false;
    final kb = HardwareKeyboard.instance;
    if (_isApple ? !kb.isMetaPressed : !kb.isControlPressed) return false;
    _openSearch();
    return true;
  }

  void _openSearch() {
    if (widget.search == null) return;
    setState(() => _searchOpen = true);
  }

  void _closeSearch() {
    if (mounted) setState(() => _searchOpen = false);
  }

  int? get _accountIndex {
    final i = widget.destinations.indexWhere((d) => d.isAccount);
    return i < 0 ? null : i;
  }

  /// Opens a destination at its own screen; the one already showing closes the pages it has open.
  void _select(int i) {
    if (i == widget.index) _tabStack.showRoot();
    setState(() {
      _moreOpen = false;
      _searchOpen = false;
    });
    widget.onSelect(i);
  }

  /// The phone's system back, one level at a time: a page open in the tab (the tab closes it itself), then More for a
  /// screen opened from there, then Home; only Home leaves the app.
  void _onPhoneBack(bool didPop, Object? _) {
    if (didPop || _tabStack.hasOpenPages) return;
    if (!_moreOpen && !widget.destinations[widget.index].primaryOnPhone) {
      setState(() => _moreOpen = true);
    } else {
      _select(0);
    }
  }

  @override
  Widget build(BuildContext context) => PaiTabStackScope(
    stack: _tabStack,
    child: PopScope<Object?>(
      canPop: widget.wide || (widget.index == 0 && !_moreOpen),
      onPopInvokedWithResult: _onPhoneBack,
      child: _frame(context),
    ),
  );

  Widget _frame(BuildContext context) {
    final d = context.design;
    if (!widget.wide) return _phone(context);
    return HudBackground(
      animate: false,
      child: HudBackdropScope(
        child: Scaffold(
          backgroundColor: d.canvas,
          body: SafeArea(
            child: Row(
              children: [
                _Sidebar(
                  destinations: widget.destinations,
                  index: widget.index,
                  onSelect: _select,
                  onSignOut: widget.onSignOut,
                  compact: !widget.extended,
                  accountIndex: _accountIndex,
                  accountName: widget.accountName,
                  onOpenSearch: widget.search == null ? null : _openSearch,
                ),
                Expanded(
                  child: ColoredBox(
                    color: d.base,
                    child: Stack(
                      children: [
                        Positioned.fill(
                          child: KeyedSubtree(key: const Key('shell-content'), child: widget.body),
                        ),
                        if (_searchOpen && widget.search != null)
                          Positioned.fill(
                            child: QuietSearchView(
                              key: const Key('shell-search'),
                              search: widget.search!,
                              onClose: _closeSearch,
                            ),
                          ),
                      ],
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

  /// A screen reached from the More page is the shell's body, not a pushed route, so it has no
  /// Navigator back button of its own; this row takes the person back to More.
  Widget _withMoreBack(BuildContext context) {
    final d = context.design;
    return Column(
      children: [
        Align(
          alignment: Alignment.centerLeft,
          child: Semantics(
            button: true,
            label: 'Back to More',
            excludeSemantics: true,
            child: InkWell(
              key: const Key('more-back'),
              borderRadius: BorderRadius.circular(8),
              onTap: () => setState(() => _moreOpen = true),
              child: Padding(
                padding: const EdgeInsets.fromLTRB(14, 0, 12, 0),
                child: SizedBox(
                  height: 44,
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      PaiIcon(PaiGlyphs.chevronLeft, size: 22, color: d.accentText, strokeWidth: 2.2),
                      const SizedBox(width: 2),
                      Text('More', style: TextStyle(fontSize: 17, color: d.accentText)),
                    ],
                  ),
                ),
              ),
            ),
          ),
        ),
        Expanded(child: widget.body),
      ],
    );
  }

  Widget _phone(BuildContext context) {
    final d = context.design;
    final primary = [
      for (var i = 0; i < widget.destinations.length; i++)
        if (widget.destinations[i].primaryOnPhone && !widget.destinations[i].isAccount) i,
    ];
    final more = [
      for (var i = 0; i < widget.destinations.length; i++)
        if (!primary.contains(i)) i,
    ];
    final onMore = _moreOpen || !primary.contains(widget.index);
    return HudBackground(
      animate: false,
      child: HudBackdropScope(
        child: Scaffold(
          backgroundColor: _moreOpen ? d.grouped : d.canvas,
          // The body stops above the tab bar. With extendBody the page ran underneath it and
          // SafeArea(bottom: false) did not pad for it, so the last rows and bottom inputs were hidden.
          extendBody: false,
          body: SafeArea(
            bottom: false,
            child: _moreOpen
                ? _MorePage(
                    destinations: widget.destinations,
                    entries: more,
                    index: widget.index,
                    onSelect: _select,
                    accountIndex: _accountIndex,
                    accountName: widget.accountName,
                    onHelp: widget.onHelp,
                    initialOffset: _moreOffset,
                    onScrolled: (offset) => _moreOffset = offset,
                  )
                : (onMore ? _withMoreBack(context) : widget.body),
          ),
          bottomNavigationBar: _TabBar(
            items: [
              for (final i in primary)
                _TabItem(
                  key: Key('tab-${widget.destinations[i].label}'),
                  destination: widget.destinations[i],
                  selected: !onMore && widget.index == i,
                  onTap: () => _select(i),
                ),
              if (more.isNotEmpty)
                _TabItem(
                  key: const Key('nav-more'),
                  destination: const PaiDestination(
                    icon: Icons.more_horiz,
                    selectedIcon: Icons.more_horiz,
                    label: 'More',
                    glyph: PaiGlyphs.more,
                  ),
                  selected: onMore,
                  onTap: () => setState(() => _moreOpen = true),
                ),
            ],
          ),
        ),
      ),
    );
  }
}

/// The phone's tab bar: 49 px plus the home-indicator inset, translucent over the page with a blur, a hairline on top.
class _TabBar extends StatelessWidget {
  const _TabBar({required this.items});
  final List<Widget> items;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final bottom = MediaQuery.paddingOf(context).bottom;
    return ClipRect(
      child: BackdropFilter(
        filter: ImageFilter.blur(sigmaX: d.glassBlur, sigmaY: d.glassBlur),
        child: Container(
          key: const Key('quiet-tabbar'),
          height: 49 + (bottom > 0 ? bottom : 0),
          padding: EdgeInsets.only(top: 7, left: 8, right: 8, bottom: bottom),
          decoration: BoxDecoration(
            color: d.base.withValues(alpha: 0.78),
            border: Border(top: BorderSide(color: d.hairline)),
          ),
          child: Semantics(
            container: true,
            label: 'Main',
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [for (final item in items) Expanded(child: item)],
            ),
          ),
        ),
      ),
    );
  }
}

class _TabItem extends StatelessWidget {
  const _TabItem({super.key, required this.destination, required this.selected, required this.onTap});
  final PaiDestination destination;
  final bool selected;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final color = selected ? context.design.accentText : context.pai.muted;
    final badge = destination.badge ?? 0;
    return Semantics(
      selected: selected,
      button: true,
      label: badge > 0 ? '${destination.label}, $badge waiting' : destination.label,
      excludeSemantics: true,
      child: InkResponse(
        onTap: onTap,
        radius: 28,
        child: SizedBox(
          height: 42,
          child: Stack(
            clipBehavior: Clip.none,
            alignment: Alignment.topCenter,
            children: [
              Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  _glyphOrIcon(destination, size: 24, color: color),
                  const SizedBox(height: 3),
                  Text(
                    destination.label,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: 10.5, fontWeight: FontWeight.w600, color: color, height: 1.2),
                  ),
                ],
              ),
              if (badge > 0)
                Positioned(
                  top: -3,
                  left: null,
                  child: Transform.translate(offset: const Offset(14, 0), child: _CountBadge(badge, red: true)),
                ),
            ],
          ),
        ),
      ),
    );
  }
}

Widget _glyphOrIcon(PaiDestination d, {required double size, required Color color, bool selected = false}) {
  final glyph = d.glyph;
  if (glyph != null) return PaiIcon(glyph, size: size, color: color);
  return Icon(selected ? d.selectedIcon : d.icon, size: size, color: color);
}

/// A count in a small pill: the accent in the sidebar, red on the phone's tab bar (as the mockups).
class _CountBadge extends StatelessWidget {
  const _CountBadge(this.count, {this.red = false});
  final int count;
  final bool red;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    return Container(
      constraints: BoxConstraints(minWidth: red ? 17 : 18),
      height: red ? 17 : 18,
      padding: const EdgeInsets.symmetric(horizontal: 5),
      alignment: Alignment.center,
      decoration: BoxDecoration(
        color: red ? const Color(0xFFDC2626) : d.accent,
        borderRadius: BorderRadius.circular(9),
      ),
      child: Text(
        count > 99 ? '99+' : '$count',
        style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600, color: red ? Colors.white : d.onAccent),
      ),
    );
  }
}

/// The phone's More page: a large title, the account card, then every destination the tab bar does not show,
/// grouped, each with its coloured tile; Help under Support when the app offers it.
class _MorePage extends StatefulWidget {
  const _MorePage({
    required this.destinations,
    required this.entries,
    required this.index,
    required this.onSelect,
    required this.accountIndex,
    required this.accountName,
    required this.onHelp,
    this.initialOffset = 0,
    this.onScrolled,
  });

  final List<PaiDestination> destinations;
  final List<int> entries;
  final int index;
  final ValueChanged<int> onSelect;
  final int? accountIndex;
  final String? accountName;
  final VoidCallback? onHelp;

  /// Where the list starts; the page is built again each time it opens.
  final double initialOffset;

  /// Told where the list is scrolled to, as it scrolls.
  final ValueChanged<double>? onScrolled;

  @override
  State<_MorePage> createState() => _MorePageState();
}

class _MorePageState extends State<_MorePage> {
  late final ScrollController _scroll = ScrollController(initialScrollOffset: widget.initialOffset)
    ..addListener(() => widget.onScrolled?.call(_scroll.offset));

  @override
  void dispose() {
    _scroll.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final destinations = widget.destinations;
    final entries = widget.entries;
    final onSelect = widget.onSelect;
    final accountName = widget.accountName;
    final d = context.design;
    final p = context.pai;
    final groups = <String, List<int>>{};
    for (final i in entries) {
      if (destinations[i].isAccount) continue;
      groups.putIfAbsent(destinations[i].group ?? 'More', () => []).add(i);
    }
    // Support (Help) sits before Developer, as in the mockup.
    final developer = groups.remove('Developer');

    Widget section(String title, List<Widget> rows) => Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Padding(
          padding: const EdgeInsets.only(left: 16, bottom: 8),
          child: Semantics(
            header: true,
            child: Text(
              d.label(title),
              style: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: p.muted),
            ),
          ),
        ),
        PaiGroup(background: d.raised, children: rows),
      ],
    );

    Widget row(PaiDestination dest, VoidCallback onTap, {Key? key}) =>
        _MoreRow(key: key, destination: dest, onTap: onTap);

    return ListView(
      key: const Key('more-sheet'),
      controller: _scroll,
      padding: EdgeInsets.fromLTRB(20, 22, 20, 28 + MediaQuery.paddingOf(context).bottom),
      children: [
        Semantics(
          header: true,
          child: Text(
            d.label('More'),
            style: TextStyle(fontSize: 32, fontWeight: FontWeight.w700, letterSpacing: -0.9, color: p.strong),
          ),
        ),
        if (widget.accountIndex != null) ...[
          const SizedBox(height: 18),
          Material(
            color: d.raised,
            shape: RoundedRectangleBorder(
              borderRadius: BorderRadius.circular(14),
              side: BorderSide(color: d.hairline),
            ),
            clipBehavior: Clip.antiAlias,
            child: InkWell(
              key: Key('more-${destinations[widget.accountIndex!].label}'),
              onTap: () => onSelect(widget.accountIndex!),
              child: Padding(
                padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
                child: Row(
                  children: [
                    PaiAvatar(paiInitials(accountName), size: 52),
                    const SizedBox(width: 12),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            'Your account',
                            style: TextStyle(fontSize: 17, fontWeight: FontWeight.w600, color: p.strong),
                          ),
                          const SizedBox(height: 2),
                          Text('Profile, server, voice, appearance', style: TextStyle(fontSize: 13, color: p.muted)),
                        ],
                      ),
                    ),
                    PaiIcon(PaiGlyphs.chevronRight, size: 14, color: p.faint),
                  ],
                ),
              ),
            ),
          ),
        ],
        for (final g in groups.entries) ...[
          const SizedBox(height: 18),
          section(g.key, [
            for (final i in g.value) row(destinations[i], () => onSelect(i), key: Key('more-${destinations[i].label}')),
          ]),
        ],
        // Support: Help, then the developer test page ("Developer test"), as in the mockup.
        if (widget.onHelp != null || developer != null) ...[
          const SizedBox(height: 18),
          section('Support', [
            if (widget.onHelp != null)
              row(
                const PaiDestination(
                  icon: Icons.help_outline,
                  selectedIcon: Icons.help,
                  label: 'Help',
                  glyph: PaiGlyphs.help,
                  tileColor: PaiTileColors.grey,
                ),
                widget.onHelp!,
                key: const Key('more-Help'),
              ),
            for (final i in developer ?? const <int>[])
              row(
                _relabel(destinations[i], 'Developer ${destinations[i].label.toLowerCase()}'),
                () => onSelect(i),
                key: Key('more-${destinations[i].label}'),
              ),
          ]),
        ],
      ],
    );
  }
}

/// [d] shown under another label (the More page calls the developer "Test" tab "Developer test").
PaiDestination _relabel(PaiDestination d, String label) => PaiDestination(
  icon: d.icon,
  selectedIcon: d.selectedIcon,
  label: label,
  primaryOnPhone: d.primaryOnPhone,
  group: d.group,
  glyph: d.glyph,
  tileColor: d.tileColor,
  isAccount: d.isAccount,
  badge: d.badge,
  detail: d.detail,
);

class _MoreRow extends StatelessWidget {
  const _MoreRow({super.key, required this.destination, required this.onTap});
  final PaiDestination destination;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    return Semantics(
      button: true,
      child: InkWell(
        onTap: onTap,
        child: ConstrainedBox(
          constraints: const BoxConstraints(minHeight: 48),
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
            child: Row(
              children: [
                if (destination.glyph != null)
                  PaiTile(destination.glyph!, color: destination.tileColor ?? PaiTileColors.grey)
                else
                  Icon(destination.icon, size: 22, color: p.muted),
                const SizedBox(width: 12),
                Expanded(
                  child: Text(destination.label, style: TextStyle(fontSize: 16, color: p.strong)),
                ),
                if (destination.detail != null) ...[
                  Text(destination.detail!, style: TextStyle(fontSize: 14, color: p.muted)),
                  const SizedBox(width: 12),
                ],
                PaiIcon(PaiGlyphs.chevronRight, size: 14, color: p.faint),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

/// The desktop sidebar (or, [compact], the tablet's icon rail).
class _Sidebar extends StatefulWidget {
  const _Sidebar({
    required this.destinations,
    required this.index,
    required this.onSelect,
    required this.onSignOut,
    required this.compact,
    required this.accountIndex,
    required this.accountName,
    this.onOpenSearch,
  });

  /// Opens the app-wide search; null = the field narrows the destinations.
  final VoidCallback? onOpenSearch;

  final List<PaiDestination> destinations;
  final int index;
  final ValueChanged<int> onSelect;
  final VoidCallback onSignOut;
  final bool compact;
  final int? accountIndex;
  final String? accountName;

  static const double width = 240;
  static const double compactWidth = 68;

  @override
  State<_Sidebar> createState() => _SidebarState();
}

class _SidebarState extends State<_Sidebar> {
  final _search = TextEditingController();
  final _searchFocus = FocusNode(debugLabel: 'sidebar search');

  @override
  void initState() {
    super.initState();
    _search.addListener(() => setState(() {}));
  }

  @override
  void dispose() {
    _search.dispose();
    _searchFocus.dispose();
    super.dispose();
  }

  bool get _isApple => defaultTargetPlatform == TargetPlatform.macOS || defaultTargetPlatform == TargetPlatform.iOS;

  /// Destinations matching the search text (all when it is empty), by index.
  List<int> get _shown {
    final q = _search.text.trim().toLowerCase();
    return [
      for (var i = 0; i < widget.destinations.length; i++)
        if (!widget.destinations[i].isAccount && (q.isEmpty || widget.destinations[i].label.toLowerCase().contains(q)))
          i,
    ];
  }

  void _openFirstMatch() {
    final shown = _shown;
    if (shown.isEmpty) return;
    widget.onSelect(shown.first);
    _search.clear();
    _searchFocus.unfocus();
  }

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final compact = widget.compact;
    // Groups in order of first appearance; the top (null) group first.
    final groups = <String?, List<int>>{null: []};
    for (final i in _shown) {
      groups.putIfAbsent(widget.destinations[i].group, () => []).add(i);
    }
    final searching = _search.text.trim().isNotEmpty;

    return CallbackShortcuts(
      bindings: {
        SingleActivator(LogicalKeyboardKey.keyK, control: !_isApple, meta: _isApple): () =>
            widget.onOpenSearch == null ? _searchFocus.requestFocus() : widget.onOpenSearch!(),
      },
      child: Focus(
        autofocus: false,
        child: Container(
          key: const Key('quiet-sidebar'),
          width: compact ? _Sidebar.compactWidth : _Sidebar.width,
          decoration: BoxDecoration(
            color: d.sidebar,
            border: Border(right: BorderSide(color: d.hairline)),
          ),
          padding: const EdgeInsets.fromLTRB(10, 14, 10, 10),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              _Brand(compact: compact),
              if (!compact) ...[
                _SearchField(
                  controller: _search,
                  focusNode: _searchFocus,
                  shortcut: _isApple ? '⌘K' : 'Ctrl K',
                  onSubmitted: _openFirstMatch,
                  onOpen: widget.onOpenSearch,
                ),
                const SizedBox(height: 8),
              ],
              Expanded(
                child: ListView(
                  padding: EdgeInsets.zero,
                  children: [
                    for (final entry in groups.entries)
                      if (entry.value.isNotEmpty) ...[
                        if (entry.key != null && compact)
                          Padding(
                            padding: const EdgeInsets.symmetric(vertical: 8, horizontal: 10),
                            child: Container(height: 1, color: d.hairline),
                          ),
                        if (entry.key != null && !compact)
                          Padding(
                            padding: const EdgeInsets.fromLTRB(10, 14, 10, 6),
                            child: Semantics(
                              header: true,
                              child: Text(
                                d.label(entry.key!),
                                style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600, color: context.pai.faint),
                              ),
                            ),
                          ),
                        for (final i in entry.value)
                          _SidebarItem(
                            destination: widget.destinations[i],
                            selected: i == widget.index,
                            compact: compact,
                            onTap: () {
                              widget.onSelect(i);
                              if (searching) _search.clear();
                            },
                          ),
                      ],
                    if (searching && _shown.isEmpty)
                      Padding(
                        padding: const EdgeInsets.all(10),
                        child: Text('Nothing matches', style: TextStyle(fontSize: 13, color: context.pai.faint)),
                      ),
                  ],
                ),
              ),
              _AccountRow(
                compact: compact,
                name: widget.accountName,
                selected: widget.accountIndex != null && widget.index == widget.accountIndex,
                onSettings: widget.accountIndex == null ? null : () => widget.onSelect(widget.accountIndex!),
                onSignOut: widget.onSignOut,
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// The PAI mark: a 26 px accent square with the ring glyph, and "PAI" (15 px semibold) unless [compact].
class _Brand extends StatelessWidget {
  const _Brand({required this.compact});
  final bool compact;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final mark = Container(
      width: 26,
      height: 26,
      alignment: Alignment.center,
      decoration: BoxDecoration(color: d.accent, borderRadius: BorderRadius.circular(8)),
      child: PaiIcon(PaiGlyphs.brand, size: 16, color: d.onAccent, strokeWidth: 2.2),
    );
    return Semantics(
      label: 'PAI',
      excludeSemantics: true,
      child: Padding(
        padding: EdgeInsets.fromLTRB(compact ? 0 : 10, 2, 10, 12),
        child: compact
            ? Center(child: mark)
            : Row(
                children: [
                  mark,
                  const SizedBox(width: 10),
                  Text(
                    'PAI',
                    style: TextStyle(
                      fontSize: 15,
                      fontWeight: FontWeight.w600,
                      letterSpacing: -0.3,
                      color: context.pai.strong,
                    ),
                  ),
                ],
              ),
      ),
    );
  }
}

class _SearchField extends StatelessWidget {
  const _SearchField({
    required this.controller,
    required this.focusNode,
    required this.shortcut,
    required this.onSubmitted,
    this.onOpen,
  });

  final TextEditingController controller;
  final FocusNode focusNode;
  final String shortcut;
  final VoidCallback onSubmitted;

  /// Opens the app-wide search instead of typing here.
  final VoidCallback? onOpen;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return Container(
      height: 30,
      padding: const EdgeInsets.symmetric(horizontal: 10),
      decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(8)),
      child: Row(
        children: [
          PaiIcon(PaiGlyphs.search, size: 15, color: p.faint),
          const SizedBox(width: 8),
          Expanded(
            child: TextField(
              key: const Key('sidebar-search'),
              controller: controller,
              focusNode: focusNode,
              readOnly: onOpen != null,
              onTap: onOpen,
              onSubmitted: (_) => onSubmitted(),
              style: TextStyle(fontSize: 13, height: 1.2, color: p.strong),
              textAlignVertical: TextAlignVertical.center,
              cursorHeight: 15,
              decoration: InputDecoration(
                isCollapsed: true,
                contentPadding: EdgeInsets.zero,
                filled: false,
                border: InputBorder.none,
                enabledBorder: InputBorder.none,
                focusedBorder: InputBorder.none,
                hintText: 'Search',
                hintStyle: TextStyle(fontSize: 13, color: p.faint),
                semanticCounterText: '',
              ),
            ),
          ),
          ExcludeSemantics(
            child: Text(
              shortcut,
              style: TextStyle(fontSize: 11, fontWeight: FontWeight.w500, color: p.faint),
            ),
          ),
        ],
      ),
    );
  }
}

/// One sidebar entry: 32 px, icon and label (13.5 px medium), the selection tint and an accent icon when selected,
/// a count badge at the right. On the compact rail: the icon alone, with a tooltip.
class _SidebarItem extends StatelessWidget {
  const _SidebarItem({required this.destination, required this.selected, required this.onTap, required this.compact});
  final PaiDestination destination;
  final bool selected;
  final VoidCallback onTap;
  final bool compact;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final badge = destination.badge ?? 0;
    final icon = _glyphOrIcon(destination, size: 18, color: selected ? d.accentText : p.muted, selected: selected);
    final Widget content = compact
        ? Tooltip(
            message: destination.label,
            child: Center(
              child: Stack(
                clipBehavior: Clip.none,
                children: [
                  icon,
                  if (badge > 0) Positioned(right: -10, top: -8, child: _CountBadge(badge)),
                ],
              ),
            ),
          )
        : Padding(
            padding: const EdgeInsets.symmetric(horizontal: 10),
            child: Row(
              children: [
                icon,
                const SizedBox(width: 10),
                Expanded(
                  child: Text(
                    destination.label,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w500, color: p.strong),
                  ),
                ),
                if (badge > 0) _CountBadge(badge),
              ],
            ),
          );
    return Padding(
      // The mockups' 2 px between entries.
      padding: const EdgeInsets.only(bottom: 2),
      child: Semantics(
        selected: selected,
        button: true,
        label: compact ? destination.label : null,
        child: Material(
          color: selected ? d.selection : Colors.transparent,
          borderRadius: BorderRadius.circular(8),
          child: InkWell(
            borderRadius: BorderRadius.circular(8),
            hoverColor: d.field,
            onTap: onTap,
            child: SizedBox(height: compact ? 40 : 32, child: content),
          ),
        ),
      ),
    );
  }
}

/// The account row at the bottom of the sidebar: avatar, "Your account", "Settings, sign out"; opens a menu with
/// Settings and Sign out.
class _AccountRow extends StatelessWidget {
  const _AccountRow({
    required this.compact,
    required this.name,
    required this.selected,
    required this.onSettings,
    required this.onSignOut,
  });

  final bool compact;
  final String? name;
  final bool selected;
  final VoidCallback? onSettings;
  final VoidCallback onSignOut;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return MenuAnchor(
      alignmentOffset: const Offset(0, 4),
      menuChildren: [
        if (onSettings != null)
          MenuItemButton(
            key: const Key('account-settings'),
            leadingIcon: PaiIcon(PaiGlyphs.edit, size: 16, color: p.muted),
            onPressed: onSettings,
            child: const Text('Settings'),
          ),
        MenuItemButton(
          key: const Key('account-sign-out'),
          leadingIcon: PaiIcon(PaiGlyphs.signOut, size: 16, color: p.muted),
          // Asked first (board SignOut): signing out by a stray click loses nothing, but is annoying.
          onPressed: () async {
            if (await confirmQuietSignOut(context)) onSignOut();
          },
          child: const Text('Sign out'),
        ),
      ],
      builder: (context, controller, _) {
        void toggle() => controller.isOpen ? controller.close() : controller.open();
        final avatar = PaiAvatar(paiInitials(name));
        return Semantics(
          button: true,
          label: 'Account and settings',
          excludeSemantics: true,
          child: Material(
            color: selected ? d.selection : Colors.transparent,
            borderRadius: BorderRadius.circular(10),
            child: InkWell(
              key: const Key('account-row'),
              borderRadius: BorderRadius.circular(10),
              hoverColor: d.field,
              onTap: toggle,
              child: Padding(
                padding: EdgeInsets.symmetric(horizontal: compact ? 0 : 10, vertical: 8),
                child: compact
                    ? Center(child: avatar)
                    : Row(
                        children: [
                          avatar,
                          const SizedBox(width: 10),
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(
                                  'Your account',
                                  style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: p.strong),
                                ),
                                Text('Settings, sign out', style: TextStyle(fontSize: 12, color: p.muted)),
                              ],
                            ),
                          ),
                          PaiIcon(PaiGlyphs.chevronUpDown, size: 14, color: p.faint),
                        ],
                      ),
              ),
            ),
          ),
        );
      },
    );
  }
}
