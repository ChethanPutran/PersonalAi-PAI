import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/profile/settings_service.dart';

void main() {
  test('dark mode is on by default, toggles, is written back and restored', () async {
    Map<String, bool>? saved;
    final s = SettingsService(onChanged: (v) async => saved = Map.of(v));
    expect(s.darkModeEnabled, isTrue);

    await s.setDarkModeEnabled(false);
    expect(s.darkModeEnabled, isFalse);
    expect(saved, {'dark_mode': false});

    final fresh = SettingsService();
    var notified = 0;
    fresh.addListener(() => notified++);
    fresh.restore(saved!);
    expect(fresh.darkModeEnabled, isFalse);
    expect(notified, 1);
  });
}
