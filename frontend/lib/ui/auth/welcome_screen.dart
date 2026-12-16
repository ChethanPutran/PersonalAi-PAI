import 'package:flutter/material.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../theme/theme.dart';
import '../widgets/pai/pai.dart';
import 'auth_quiet_widgets.dart';

/// Whether an account has seen the welcome page on this device: it is shown once, right after the account was
/// created here, never again (a flag per user id in the app's preferences).
abstract final class WelcomeOnce {
  static String _key(String userId) => 'welcome.shown.$userId';

  /// True when [userId] has not been welcomed on this device yet. Never throws (no preferences = not shown).
  static Future<bool> shouldShow(String userId) async {
    try {
      final prefs = await SharedPreferences.getInstance();
      return !(prefs.getBool(_key(userId)) ?? false);
    } catch (_) {
      return false;
    }
  }

  /// Remembers that [userId] was welcomed. Best effort.
  static Future<void> markShown(String userId) async {
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setBool(_key(userId), true);
    } catch (_) {
      /* shown again next time at worst */
    }
  }
}

/// "Welcome to PAI" (boards Welcome and PhoneWelcome, PAI-FE-011), shown once after a new account was created on
/// this device: the server it is connected to, then the two things that make PAI useful (pair this device, add a
/// computer that does the work). The steps explain; they do not run anything. Continue and "Skip for now" both
/// call [onDone] (the app then shows Home, where Devices is one tap away).
class WelcomeScreen extends StatelessWidget {
  const WelcomeScreen({super.key, required this.serverUrl, required this.onDone});

  final String serverUrl;
  final VoidCallback onDone;

  @override
  Widget build(BuildContext context) {
    final phone = paiIsPhone(context);
    final host = QuietAuthServerCard.hostOf(serverUrl);
    final steps = Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        _Step(
          key: const Key('welcome-step-server'),
          glyph: PaiGlyphs.check,
          color: const Color(0xFF15803D),
          title: 'Server connected',
          text: host,
        ),
        const SizedBox(height: 10),
        _Step(
          glyph: PaiGlyphs.phone,
          color: PaiTileColors.blue,
          title: 'Pair this device',
          text: 'Open PAI on a computer you want to use and approve this device.',
        ),
        const SizedBox(height: 10),
        _Step(
          glyph: PaiGlyphs.laptop,
          color: PaiTileColors.grey,
          title: 'Add a computer',
          text: 'Install PAI on the computer that will do the work.',
        ),
      ],
    );
    final buttons = Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      mainAxisSize: MainAxisSize.min,
      children: [
        KeyedSubtree(
          key: const Key('welcome-continue'),
          child: QuietAuthButton(label: 'Continue', onPressed: onDone),
        ),
        SizedBox(height: phone ? 10 : 16),
        Center(
          child: QuietAuthLink(key: const Key('welcome-skip'), label: 'Skip for now', onPressed: onDone),
        ),
      ],
    );
    final heading = const QuietAuthHeading(
      title: 'Welcome to PAI',
      subtitle: 'Your account is ready. Two steps left before PAI can work on your devices.',
    );
    if (phone) {
      return QuietAuthFrame(
        phoneTop: 72,
        phoneBottom: buttons,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [heading, const SizedBox(height: 24), steps],
        ),
      );
    }
    return QuietAuthFrame(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        mainAxisSize: MainAxisSize.min,
        children: [heading, const SizedBox(height: 22), steps, const SizedBox(height: 16), buttons],
      ),
    );
  }
}

class _Step extends StatelessWidget {
  const _Step({super.key, required this.glyph, required this.color, required this.title, required this.text});

  final PaiGlyph glyph;
  final Color color;
  final String title;
  final String text;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return Container(
      padding: const EdgeInsets.fromLTRB(14, 14, 14, 14),
      decoration: BoxDecoration(
        color: d.raised,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: d.hairline),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          PaiTile(glyph, color: color, size: 32),
          const SizedBox(width: 14),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  title,
                  style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
                ),
                const SizedBox(height: 1),
                Text(text, style: TextStyle(fontSize: 13.5, height: 1.4, color: p.muted)),
              ],
            ),
          ),
        ],
      ),
    );
  }
}
