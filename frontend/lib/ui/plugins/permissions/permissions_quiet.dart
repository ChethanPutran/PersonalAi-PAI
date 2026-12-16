part of 'permissions_screen.dart';

// The quiet look's saved permissions (boards Permissions and PhonePermissions, PAI-FE-011): one grouped card per
// plugin, a row per remembered approval with what it is pinned to, its scope, when it ends and Revoke. Loading,
// revoking (confirm first, put back if the server refuses) and the error/empty states are the HUD screen's.

extension _QuietPermissions on _PermissionsScreenState {
  /// What the approval is pinned to, as the board writes it: "command: git status", "any parameters".
  String _pinned(ConsentGrant g) => switch (g.binding.mode) {
    BindingMode.any => 'any parameters',
    BindingMode.keys => g.binding.keys.isEmpty ? 'no parameters' : 'same ${g.binding.keys.join(', ')}',
    BindingMode.exact =>
      (g.paramsPreview == null || g.paramsPreview!.isEmpty)
          ? 'exact parameters'
          : g.paramsPreview!.replaceAll('=', ': ').replaceAll(', ', ' · '),
  };

  bool _matches(ConsentGrant g) {
    final q = _quietQuery.trim().toLowerCase();
    if (q.isEmpty) return true;
    return [g.capability, g.pluginId, g.deviceLabel, g.paramsPreview ?? ''].any((x) => x.toLowerCase().contains(q));
  }

  Widget _quietBuild(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    final canPop = Navigator.of(context).canPop();
    final back = canPop
        ? Semantics(
            button: true,
            label: 'Back to ${widget.backLabel}',
            excludeSemantics: true,
            child: InkWell(
              key: const Key('permissions-back'),
              borderRadius: BorderRadius.circular(8),
              onTap: () => Navigator.of(context).maybePop(),
              child: SizedBox(
                height: phone ? 44 : 30,
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    PaiIcon(
                      PaiGlyphs.chevronLeft,
                      size: phone ? 22 : 15,
                      color: d.accentText,
                      strokeWidth: phone ? 2.2 : 2,
                    ),
                    const SizedBox(width: 2),
                    Text(
                      widget.backLabel,
                      style: TextStyle(fontSize: phone ? 16 : 13, fontWeight: FontWeight.w500, color: d.accentText),
                    ),
                  ],
                ),
              ),
            ),
          )
        : null;
    final reload = PaiIconButton(
      key: const Key('permissions-reload'),
      glyph: PaiGlyphs.refresh,
      tooltip: 'Reload permissions',
      onPressed: _loading ? null : _load,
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
                padding: const EdgeInsets.only(left: 14, right: 8),
                child: Row(children: [back ?? const SizedBox(height: 44), const Spacer(), reload]),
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
                    if (back != null) ...[back, const SizedBox(width: 14)],
                    Expanded(
                      child: Text(
                        'Permissions',
                        style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
                      ),
                    ),
                    reload,
                  ],
                ),
              ),
            Expanded(
              child: RefreshIndicator(
                onRefresh: _load,
                child: ListView(
                  key: const Key('permissions-list'),
                  padding: EdgeInsets.fromLTRB(20, phone ? 4 : 32, 20, 32),
                  children: [
                    Center(
                      child: ConstrainedBox(
                        constraints: const BoxConstraints(maxWidth: 760),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.stretch,
                          children: _quietContent(context, phone),
                        ),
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

  List<Widget> _quietContent(BuildContext context, bool phone) {
    final d = context.design;
    final p = context.pai;
    final out = <Widget>[
      PaiLargeTitle(
        phone ? 'Permissions' : 'Saved permissions',
        subtitle: phone
            ? 'Approvals you chose to remember. Revoke one and PAI asks again next time.'
            : 'When you choose “Allow for this session” or “Always allow”, it shows up here so you can revoke it at '
                  'any time. Risky actions are pinned to the exact command or file.',
      ),
      const SizedBox(height: 16),
    ];
    final grants = _grants;
    if (grants == null && _error != null) {
      out.add(
        Container(
          key: const Key('permissions-error'),
          padding: const EdgeInsets.all(16),
          decoration: BoxDecoration(
            color: d.raised,
            borderRadius: BorderRadius.circular(12),
            border: Border.all(color: d.hairline),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                'Could not load permissions',
                style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600, color: p.strong),
              ),
              const SizedBox(height: 4),
              Text(
                'Check your connection and try again. ${_PermissionsScreenState._message(_error!)}',
                style: TextStyle(fontSize: 13, color: p.muted),
              ),
              const SizedBox(height: 12),
              PaiPillButton(key: const Key('permissions-retry'), label: 'Try again', radius: 8, onPressed: _load),
            ],
          ),
        ),
      );
      return out;
    }
    if (grants == null) {
      out.add(
        const Padding(
          padding: EdgeInsets.only(top: 24),
          child: Center(child: CircularProgressIndicator(strokeWidth: 2)),
        ),
      );
      return out;
    }
    if (grants.isEmpty) {
      out.add(
        Padding(
          padding: const EdgeInsets.only(top: 8),
          child: Text(
            'No saved permissions. When you choose “Allow for this session” or “Always allow”, it shows up here.',
            key: const Key('permissions-empty'),
            style: TextStyle(fontSize: 13.5, color: p.muted),
          ),
        ),
      );
      return out;
    }

    if (phone) {
      out.add(
        Padding(
          padding: const EdgeInsets.only(bottom: 14),
          child: Container(
            height: 38,
            padding: const EdgeInsets.symmetric(horizontal: 10),
            decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(10)),
            child: Row(
              children: [
                PaiIcon(PaiGlyphs.search, size: 16, color: p.muted),
                const SizedBox(width: 8),
                Expanded(
                  child: TextField(
                    key: const Key('permissions-search'),
                    onChanged: (v) => _set(() => _quietQuery = v),
                    style: TextStyle(fontSize: 16, color: p.strong),
                    textAlignVertical: TextAlignVertical.center,
                    decoration: InputDecoration(
                      isCollapsed: true,
                      filled: false,
                      hintText: 'Search',
                      hintStyle: TextStyle(fontSize: 16, color: p.faint),
                      border: InputBorder.none,
                      enabledBorder: InputBorder.none,
                      focusedBorder: InputBorder.none,
                    ),
                  ),
                ),
              ],
            ),
          ),
        ),
      );
    }

    final shown = grants.where(_matches).toList();
    final byPlugin = <String, List<ConsentGrant>>{};
    for (final g in shown) {
      byPlugin.putIfAbsent(g.pluginId.isEmpty ? 'Other' : g.pluginId, () => []).add(g);
    }
    final plugins = byPlugin.keys.toList()..sort();
    for (final plugin in plugins) {
      final items = byPlugin[plugin]!
        ..sort((a, b) {
          final c = a.capability.compareTo(b.capability);
          return c != 0 ? c : a.deviceLabel.compareTo(b.deviceLabel);
        });
      out.add(
        Padding(
          padding: const EdgeInsets.fromLTRB(4, 6, 4, 8),
          child: Row(
            children: [
              Expanded(
                child: Text(
                  plugin,
                  key: Key('permissions-group-$plugin'),
                  style: TextStyle(fontSize: phone ? 13 : 14, fontWeight: FontWeight.w700, color: p.strong),
                ),
              ),
              Text('${items.length}', style: TextStyle(fontSize: 12, color: p.muted)),
            ],
          ),
        ),
      );
      out.add(
        Container(
          margin: const EdgeInsets.only(bottom: 18),
          decoration: BoxDecoration(
            color: phone ? d.raised : d.grouped,
            borderRadius: BorderRadius.circular(12),
            border: Border.all(color: d.hairline),
          ),
          child: Column(
            children: [
              for (var i = 0; i < items.length; i++) ...[
                if (i > 0) Divider(height: 1, thickness: 1, color: d.hairline),
                _quietGrant(context, items[i], phone),
              ],
            ],
          ),
        ),
      );
    }
    if (shown.isEmpty) {
      out.add(
        Text(
          'Nothing matches “$_quietQuery”.',
          key: const Key('permissions-no-match'),
          style: TextStyle(fontSize: 13.5, color: p.muted),
        ),
      );
    }
    out.add(
      Padding(
        padding: const EdgeInsets.fromLTRB(4, 0, 4, 0),
        child: Text(
          'High-risk actions such as shell commands are never remembered for always: at most for this session, '
          'and only for the exact command.',
          style: TextStyle(fontSize: 12.5, height: 1.45, color: p.muted),
        ),
      ),
    );
    return out;
  }

  Widget _scopePill(BuildContext context, ConfirmationScope scope) {
    final p = context.pai;
    final (label, color) = switch (scope) {
      ConfirmationScope.always => ('Always', p.amber),
      ConfirmationScope.session => ('Session', context.design.accent),
      ConfirmationScope.once => ('Once', p.muted),
    };
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
      decoration: BoxDecoration(color: color.withValues(alpha: 0.14), borderRadius: BorderRadius.circular(20)),
      child: Text(
        label,
        style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w700, color: color),
      ),
    );
  }

  Widget _quietGrant(BuildContext context, ConsentGrant g, bool phone) {
    final d = context.design;
    final p = context.pai;
    final busy = _revoking.contains(g.id);
    final (glyph, color) = pluginTile(g.pluginId.isEmpty ? g.capability : g.pluginId);
    final revoke = phone
        ? TextButton(
            key: Key('revoke-${g.id}'),
            onPressed: busy ? null : () => _revoke(g),
            child: Text(
              'Revoke',
              style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.red),
            ),
          )
        : OutlinedButton(
            key: Key('revoke-${g.id}'),
            style: OutlinedButton.styleFrom(
              minimumSize: const Size(0, 30),
              padding: const EdgeInsets.symmetric(horizontal: 12),
              backgroundColor: d.raised,
              side: BorderSide(color: d.hairlineStrong),
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(7)),
            ),
            onPressed: busy ? null : () => _revoke(g),
            child: Text(
              'Revoke',
              style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.red),
            ),
          );
    // The board's short form: when it ends and how often it was used (the HUD card adds when it was last used).
    final used = switch (g.useCount) {
      0 => 'never used',
      1 => 'used once',
      final n => 'used $n times',
    };
    final when = '${g.expiryWords} · $used';
    final pinned = Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
      decoration: BoxDecoration(
        color: d.raised,
        borderRadius: BorderRadius.circular(6),
        border: Border.all(color: d.hairline),
      ),
      child: Text(
        _pinned(g),
        key: Key('pinned-${g.id}'),
        style: PaiText.mono(size: 12.5, color: p.strong),
      ),
    );

    if (phone) {
      // The phone board: the capability, what it is pinned to underneath, the scope pill and Revoke.
      return Padding(
        key: Key('grant-${g.id}'),
        padding: const EdgeInsets.fromLTRB(14, 10, 4, 10),
        child: Row(
          children: [
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    g.capability,
                    style: PaiText.mono(size: 14.5, color: p.strong).copyWith(fontWeight: FontWeight.w600),
                  ),
                  const SizedBox(height: 2),
                  Text(
                    _pinned(g),
                    key: Key('pinned-${g.id}'),
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: 13, color: p.muted),
                  ),
                  Text(
                    when,
                    key: Key('when-${g.id}'),
                    style: TextStyle(fontSize: 12, color: p.faint),
                  ),
                ],
              ),
            ),
            const SizedBox(width: 8),
            _scopePill(context, g.scope),
            busy
                ? const Padding(
                    padding: EdgeInsets.all(14),
                    child: SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2)),
                  )
                : revoke,
          ],
        ),
      );
    }

    return Padding(
      key: Key('grant-${g.id}'),
      padding: EdgeInsets.symmetric(horizontal: phone ? 14 : 14, vertical: phone ? 12 : 14),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          if (!phone) ...[PaiTile(glyph, color: color, size: 26), const SizedBox(width: 14)],
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Wrap(
                  spacing: 8,
                  runSpacing: 4,
                  crossAxisAlignment: WrapCrossAlignment.center,
                  children: [
                    Text(
                      g.capability,
                      style: PaiText.mono(size: 13, color: p.strong).copyWith(fontWeight: FontWeight.w700),
                    ),
                    Text('on ${g.deviceLabel}', style: TextStyle(fontSize: 12.5, color: p.muted)),
                    if (!phone) _scopePill(context, g.scope),
                  ],
                ),
                const SizedBox(height: 6),
                pinned,
                const SizedBox(height: 6),
                Text(
                  when,
                  key: Key('when-${g.id}'),
                  style: TextStyle(fontSize: 12, color: p.muted),
                ),
              ],
            ),
          ),
          const SizedBox(width: 10),
          if (phone) ...[
            Padding(padding: const EdgeInsets.only(top: 6), child: _scopePill(context, g.scope)),
            const SizedBox(width: 2),
          ],
          busy
              ? const Padding(
                  padding: EdgeInsets.all(8),
                  child: SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2)),
                )
              : revoke,
        ],
      ),
    );
  }
}
