import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/plugins/plugin_installer.dart';
import 'package:pai_mobile/plugins/plugin_repository.dart';

void main() {
  test('a package within the caps passes', () {
    PluginInstaller.ensureWithinLimits(archiveBytes: 1024, expandedBytes: 4096, entries: 12);
  });

  test('an oversized archive, expansion or file count is refused', () {
    expect(() => PluginInstaller.ensureWithinLimits(archiveBytes: PluginInstaller.maxArchiveBytes + 1),
        throwsA(isA<PluginRepositoryException>()));
    expect(() => PluginInstaller.ensureWithinLimits(expandedBytes: PluginInstaller.maxExpandedBytes + 1),
        throwsA(isA<PluginRepositoryException>()));
    expect(() => PluginInstaller.ensureWithinLimits(entries: PluginInstaller.maxArchiveEntries + 1),
        throwsA(isA<PluginRepositoryException>()));
  });
}
