/// The two looks of the app, chosen by the server (`appearance.look`, `GET /appearance`; design PAI-FE-011).
enum AppLook {
  /// Calm layered surfaces and one accent for what matters: the 2026-12 redesign, and the default.
  quiet('quiet'),

  /// The original sci-fi heads-up-display look: cyan borders, corner brackets, display fonts.
  hud('hud'),

  /// A value this build does not know (a newer server); shown as [quiet].
  unknown('unknown');

  const AppLook(this.wire);

  /// The value on the wire and in storage.
  final String wire;

  /// What a missing or unknown value means.
  static const AppLook fallback = AppLook.quiet;

  /// Tolerant parse: `null` is [fallback], an unknown string is [unknown].
  static AppLook fromWire(String? value) {
    if (value == null) return fallback;
    for (final look in values) {
      if (look.wire == value) return look;
    }
    return unknown;
  }

  /// The look to actually draw: [unknown] is drawn as [fallback].
  AppLook get effective => this == unknown ? fallback : this;
}
