import 'package:flutter/material.dart';

import '../theme/theme.dart';
import '../widgets/pai/pai.dart';

// The quiet look's signed-out pages share one frame and a few parts (boards SignIn, SignUp, ServerPicker,
// ForgotPassword, Welcome and their phone versions, PAI-FE-011): on desktop what PAI is on the left and the page
// on the right; on a phone one column on the grouped background with a quiet line at the bottom.

/// The PAI mark: an accent square with the ring glyph.
class QuietAuthBrandMark extends StatelessWidget {
  const QuietAuthBrandMark({super.key, required this.size});

  final double size;

  @override
  Widget build(BuildContext context) => Container(
    width: size,
    height: size,
    alignment: Alignment.center,
    decoration: BoxDecoration(color: PaiTileColors.blue, borderRadius: BorderRadius.circular(size * 0.28)),
    child: PaiIcon(PaiGlyphs.brand, size: size * 0.55, color: Colors.white, strokeWidth: 2.2),
  );
}

/// Desktop: the left panel (mark, "One assistant across all your devices", three points, "Need help?") and [child]
/// centred on the right, at most 380 wide. Phone: [child] in a scrolling column and [phoneFooter] at the bottom.
/// [phoneBottom] (buttons the phone board pins to the bottom) sits above the footer, outside the scroll.
class QuietAuthFrame extends StatelessWidget {
  const QuietAuthFrame({super.key, required this.child, this.phoneFooter, this.phoneBottom, this.phoneTop = 60});

  final Widget child;
  final String? phoneFooter;
  final Widget? phoneBottom;

  /// Space above the phone column: 60 under a centred mark, less under a back chevron.
  final double phoneTop;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    if (paiIsPhone(context)) {
      return Scaffold(
        backgroundColor: d.grouped,
        resizeToAvoidBottomInset: true,
        body: SafeArea(
          child: Column(
            children: [
              Expanded(
                child: SingleChildScrollView(padding: EdgeInsets.fromLTRB(24, phoneTop, 24, 24), child: child),
              ),
              if (phoneBottom != null) Padding(padding: const EdgeInsets.fromLTRB(24, 0, 24, 12), child: phoneBottom),
              if (phoneFooter != null)
                Padding(
                  padding: const EdgeInsets.fromLTRB(24, 0, 24, 14),
                  child: Text(
                    phoneFooter!,
                    textAlign: TextAlign.center,
                    style: TextStyle(fontSize: 12.5, color: context.pai.muted),
                  ),
                ),
            ],
          ),
        ),
      );
    }
    return Scaffold(
      backgroundColor: d.base,
      resizeToAvoidBottomInset: true,
      body: Row(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Expanded(
            flex: 9,
            child: Container(
              decoration: BoxDecoration(
                color: d.grouped,
                border: Border(right: BorderSide(color: d.hairline)),
              ),
              padding: const EdgeInsets.fromLTRB(64, 56, 64, 52),
              child: const _Pitch(),
            ),
          ),
          Expanded(
            flex: 11,
            child: Center(
              child: SingleChildScrollView(
                padding: const EdgeInsets.symmetric(horizontal: 40, vertical: 32),
                child: ConstrainedBox(constraints: const BoxConstraints(maxWidth: 380), child: child),
              ),
            ),
          ),
        ],
      ),
    );
  }
}

class _Pitch extends StatelessWidget {
  const _Pitch();

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    Widget point(PaiGlyph g, Color c, String title, String text) => Padding(
      padding: const EdgeInsets.only(bottom: 18),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          PaiTile(g, color: c, size: 32),
          const SizedBox(width: 14),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  title,
                  style: TextStyle(fontSize: 14.5, fontWeight: FontWeight.w600, color: p.strong),
                ),
                const SizedBox(height: 1),
                Text(text, style: TextStyle(fontSize: 13.5, height: 1.35, color: p.muted)),
              ],
            ),
          ),
        ],
      ),
    );
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Row(
          children: [
            const QuietAuthBrandMark(size: 34),
            const SizedBox(width: 10),
            Text(
              'PAI',
              style: TextStyle(fontSize: 19, fontWeight: FontWeight.w700, color: p.strong),
            ),
          ],
        ),
        const Spacer(),
        ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 420),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                'One assistant across all your devices',
                style: TextStyle(
                  fontSize: 36,
                  fontWeight: FontWeight.w700,
                  letterSpacing: -1.2,
                  height: 1.18,
                  color: p.strong,
                ),
              ),
              const SizedBox(height: 28),
              point(
                PaiGlyphs.laptop,
                PaiTileColors.blue,
                'Runs where it should',
                'Ask on your phone, let the desktop do the work.',
              ),
              point(
                PaiGlyphs.shield,
                PaiTileColors.amber,
                'Asks before risky steps',
                'You approve deletes, commands and anything that costs money.',
              ),
              point(
                PaiGlyphs.server,
                PaiTileColors.teal,
                'Keeps your data on your server',
                'Notes, files and history stay where you run PAI.',
              ),
            ],
          ),
        ),
        const Spacer(),
        Text('Need help? Ask your admin', style: TextStyle(fontSize: 12.5, color: p.muted)),
      ],
    );
  }
}

/// A page title (26 bold) and its line of explanation; centred on a phone page that starts with the mark.
class QuietAuthHeading extends StatelessWidget {
  const QuietAuthHeading({super.key, required this.title, required this.subtitle, this.center = false});

  final String title;
  final String subtitle;
  final bool center;

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    final phone = paiIsPhone(context);
    final align = center ? TextAlign.center : TextAlign.start;
    return Column(
      crossAxisAlignment: center ? CrossAxisAlignment.center : CrossAxisAlignment.start,
      children: [
        Text(
          title,
          textAlign: align,
          style: TextStyle(fontSize: 26, fontWeight: FontWeight.w700, letterSpacing: -0.7, color: p.strong),
        ),
        const SizedBox(height: 6),
        Text(
          subtitle,
          textAlign: align,
          style: TextStyle(fontSize: phone ? 15 : 14, height: 1.4, color: p.muted),
        ),
      ],
    );
  }
}

/// "‹ Back to sign in" above a desktop page; a lone chevron on a phone.
class QuietAuthBack extends StatelessWidget {
  const QuietAuthBack({super.key, required this.onTap, this.label = 'Back to sign in'});

  final VoidCallback onTap;
  final String label;

  @override
  Widget build(BuildContext context) {
    final accent = context.design.accentText;
    final phone = paiIsPhone(context);
    return Align(
      alignment: Alignment.centerLeft,
      child: Semantics(
        button: true,
        label: label,
        excludeSemantics: true,
        child: InkWell(
          key: const Key('auth-back'),
          onTap: onTap,
          borderRadius: BorderRadius.circular(6),
          child: Padding(
            padding: const EdgeInsets.symmetric(vertical: 4),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                PaiIcon(PaiGlyphs.chevronLeft, size: phone ? 20 : 14, color: accent, strokeWidth: phone ? 2 : 1.8),
                if (!phone) ...[
                  const SizedBox(width: 8),
                  Text(
                    label,
                    style: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: accent),
                  ),
                ],
              ],
            ),
          ),
        ),
      ),
    );
  }
}

/// The input look of these pages: a boxed field on desktop, a bare field inside the phone card.
InputDecoration quietAuthFieldDecoration(BuildContext context, {String? hint, Widget? suffix, bool boxed = true}) {
  final d = context.design;
  final p = context.pai;
  OutlineInputBorder b(Color c, [double w = 1]) => OutlineInputBorder(
    borderRadius: BorderRadius.circular(10),
    borderSide: BorderSide(color: c, width: w),
  );
  return InputDecoration(
    isDense: true,
    hintText: hint,
    hintStyle: TextStyle(fontSize: 15, color: p.faint),
    filled: boxed,
    fillColor: d.raised,
    contentPadding: boxed ? const EdgeInsets.symmetric(horizontal: 13, vertical: 11) : EdgeInsets.zero,
    border: boxed ? b(d.hairlineStrong) : InputBorder.none,
    enabledBorder: boxed ? b(d.hairlineStrong) : InputBorder.none,
    focusedBorder: boxed ? b(d.accent, 1.5) : InputBorder.none,
    suffixIcon: suffix,
    suffixIconConstraints: const BoxConstraints(minWidth: 0, minHeight: 0),
  );
}

/// Labelled fields: on desktop a bold label over each boxed field; on a phone one card with a small grey label in
/// each row and hairlines between them. Give the fields [quietAuthFieldDecoration] with `boxed: !phone`.
class QuietAuthFields extends StatelessWidget {
  const QuietAuthFields({super.key, required this.fields});

  final List<(String, Widget)> fields;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    Widget label(String text) => Padding(
      padding: const EdgeInsets.only(bottom: 6),
      child: Text(
        text,
        style: TextStyle(
          fontSize: phone ? 12.5 : 13,
          fontWeight: phone ? FontWeight.w500 : FontWeight.w600,
          color: phone ? p.muted : p.strong,
        ),
      ),
    );
    if (!phone) {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          for (final (i, (name, field)) in fields.indexed) ...[
            if (i > 0) const SizedBox(height: 16),
            label(name),
            field,
          ],
        ],
      );
    }
    return Container(
      decoration: BoxDecoration(
        color: d.raised,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: d.hairline),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          for (final (i, (name, field)) in fields.indexed) ...[
            if (i > 0) Divider(height: 1, thickness: 1, color: d.hairline, indent: 14),
            Padding(
              padding: const EdgeInsets.fromLTRB(14, 10, 14, 10),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [label(name), field]),
            ),
          ],
        ],
      ),
    );
  }
}

/// A red-tinted line saying what went wrong, read out by screen readers when it appears.
class QuietAuthError extends StatelessWidget {
  const QuietAuthError({super.key, required this.message});

  final String message;

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    return Semantics(
      liveRegion: true,
      child: Container(
        padding: const EdgeInsets.all(12),
        decoration: BoxDecoration(color: p.red.withValues(alpha: 0.10), borderRadius: BorderRadius.circular(10)),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            PaiIcon(PaiGlyphs.error, size: 16, color: p.red),
            const SizedBox(width: 8),
            Expanded(
              child: Text(message, style: TextStyle(fontSize: 13, height: 1.4, color: p.strong)),
            ),
          ],
        ),
      ),
    );
  }
}

/// A green-tinted confirmation (for example "Your password was changed").
class QuietAuthNotice extends StatelessWidget {
  const QuietAuthNotice({super.key, required this.message, this.positive = false});

  final String message;
  final bool positive;

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    final c = positive ? p.green : p.amber;
    return Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(color: c.withValues(alpha: 0.12), borderRadius: BorderRadius.circular(10)),
      child: Text(message, style: TextStyle(fontSize: 13, height: 1.4, color: p.strong)),
    );
  }
}

/// The page's main button: 42 high on desktop, 52 on a phone, with the boards' larger label (bigger than the
/// in-app pill buttons).
class QuietAuthButton extends StatelessWidget {
  const QuietAuthButton({super.key, required this.label, required this.onPressed});

  final String label;
  final VoidCallback? onPressed;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    final r = BorderRadius.circular(phone ? 14 : 10);
    return Semantics(
      button: true,
      enabled: onPressed != null,
      label: label,
      excludeSemantics: true,
      child: Opacity(
        opacity: onPressed == null ? 0.55 : 1,
        child: Material(
          color: d.accent,
          borderRadius: r,
          child: InkWell(
            onTap: onPressed,
            borderRadius: r,
            child: SizedBox(
              height: phone ? 52 : 42,
              child: Center(
                child: Text(
                  label,
                  style: TextStyle(fontSize: phone ? 16.5 : 15, fontWeight: FontWeight.w600, color: d.onAccent),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// A text link in the accent colour (15 on a phone, 13 on desktop).
class QuietAuthLink extends StatelessWidget {
  const QuietAuthLink({super.key, required this.label, required this.onPressed});

  final String label;
  final VoidCallback? onPressed;

  @override
  Widget build(BuildContext context) {
    final phone = paiIsPhone(context);
    return TextButton(
      onPressed: onPressed,
      style: TextButton.styleFrom(
        padding: phone ? const EdgeInsets.symmetric(horizontal: 8) : EdgeInsets.zero,
        minimumSize: const Size(0, 32),
        tapTargetSize: MaterialTapTargetSize.shrinkWrap,
      ),
      child: Text(
        label,
        style: TextStyle(fontSize: phone ? 15 : 13, fontWeight: FontWeight.w500, color: context.design.accentText),
      ),
    );
  }
}

/// The server row: "Server" over the address (the whole URL on desktop, the host on a phone) and "Change".
class QuietAuthServerCard extends StatelessWidget {
  const QuietAuthServerCard({super.key, required this.url, this.onChange, this.changeLabel = 'Change'});

  final String url;
  final VoidCallback? onChange;
  final String changeLabel;

  /// The host and a port other than 80/443, for the phone row.
  static String hostOf(String url) {
    final u = Uri.tryParse(url);
    if (u == null || u.host.isEmpty) return url;
    return u.hasPort && u.port != 80 && u.port != 443 ? '${u.host}:${u.port}' : u.host;
  }

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    return Container(
      key: const Key('login-server'),
      padding: EdgeInsets.fromLTRB(14, phone ? 10 : 9, 8, phone ? 10 : 9),
      decoration: BoxDecoration(
        color: phone ? d.raised : d.grouped,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: d.hairline),
      ),
      child: Row(
        children: [
          phone
              ? PaiTile(PaiGlyphs.server, color: PaiTileColors.grey, size: 28)
              : PaiIcon(PaiGlyphs.server, size: 16, color: p.muted),
          SizedBox(width: phone ? 12 : 10),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  'Server',
                  style: TextStyle(fontSize: phone ? 13 : 11.5, color: p.muted),
                ),
                Text(
                  phone ? hostOf(url) : url,
                  key: const Key('login-server-host'),
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(fontSize: phone ? 15 : 14, fontWeight: FontWeight.w600, color: p.strong),
                ),
              ],
            ),
          ),
          if (onChange != null)
            TextButton(
              key: const Key('login-server-change'),
              onPressed: onChange,
              style: TextButton.styleFrom(
                minimumSize: Size(0, phone ? 40 : 30),
                padding: const EdgeInsets.symmetric(horizontal: 6),
                tapTargetSize: MaterialTapTargetSize.shrinkWrap,
              ),
              child: Text(
                changeLabel,
                style: TextStyle(fontSize: phone ? 15 : 13, fontWeight: FontWeight.w600, color: d.accentText),
              ),
            ),
        ],
      ),
    );
  }
}
