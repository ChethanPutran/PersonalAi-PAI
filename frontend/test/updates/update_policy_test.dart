import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/updates/update_policy.dart';
import 'package:pai_mobile/updates/update_version.dart';

import 'test_support.dart';

UpdateSelection select(
  List<Map<String, dynamic>> releases, {
  String installed = '1.0.0',
  int installedCode = 10,
  ReleaseChannel channel = ReleaseChannel.stable,
  String arch = 'arm64',
  Map<String, String?> known = const {},
  bool Function(String)? isBad,
  String? pin,
  String? maxVersion,
  String device = 'd1',
}) =>
    selectUpdate(
      manifest: parsedManifest(manifestJson(channel: channel.wire, components: releases)),
      channel: channel,
      installedVersion: installed,
      installedVersionCode: installedCode,
      arch: arch,
      deviceId: device,
      known: known,
      isBad: isBad,
      pin: pin,
      maxVersion: maxVersion,
    );

void main() {
  test('picks the newest newer release', () {
    final s = select([
      releaseJson(version: '1.1.0', versionCode: 11),
      releaseJson(version: '1.2.0', versionCode: 12),
      releaseJson(version: '0.9.0', versionCode: 9),
    ]);
    expect(s.candidate?.version, '1.2.0');
  });

  test('nothing newer -> no candidate, no rejection', () {
    final s = select([releaseJson(version: '1.0.0', versionCode: 10)]);
    expect(s.candidate, isNull);
    expect(s.rejections, isEmpty);
  });

  test('stable client rejects a beta release (and falls back to the older stable one)', () {
    final s = select([
      releaseJson(version: '1.2.0b1', versionCode: 12),
      releaseJson(version: '1.1.0', versionCode: 11),
    ]);
    expect(s.candidate?.version, '1.1.0');
    expect(s.rejections.single.code, 'channel');
  });

  test('beta client accepts a beta release', () {
    final s = select([releaseJson(version: '1.2.0b1', versionCode: 12)], channel: ReleaseChannel.beta);
    expect(s.candidate?.version, '1.2.0b1');
  });

  test('pin and max version', () {
    final rels = [releaseJson(version: '1.1.0', versionCode: 11), releaseJson(version: '1.2.0', versionCode: 12)];
    expect(select(rels, pin: '1.1.0').candidate?.version, '1.1.0');
    expect(select(rels, maxVersion: '1.1.5').candidate?.version, '1.1.0');
    expect(select(rels, maxVersion: '1.0.5').candidate, isNull);
  });

  test('min_updater above ours is rejected', () {
    final s = select([releaseJson(minUpdater: 2)]);
    expect(s.candidate, isNull);
    expect(s.rejections.single.code, 'updater_too_old');
  });

  test('known-bad versions are skipped', () {
    final s = select([
      releaseJson(version: '1.2.0', versionCode: 12),
      releaseJson(version: '1.1.0', versionCode: 11),
    ], isBad: (v) => v == '1.2.0');
    expect(s.candidate?.version, '1.1.0');
    expect(s.rejections.single.code, 'known_bad');
  });

  group('requires', () {
    final rel = releaseJson(requires: {'backend': '>=1.0.0'});

    test('unknown version blocks', () {
      final s = select([rel]);
      expect(s.candidate, isNull);
      expect(s.rejections.single.code, 'requires_unknown');
    });

    test('unsatisfied blocks, satisfied passes', () {
      expect(select([rel], known: {'backend': '0.9.0'}).rejections.single.code, 'requires_unsatisfied');
      expect(select([rel], known: {'backend': '1.0.0'}).candidate, isNotNull);
    });

    test('an unparseable known version counts as unknown', () {
      expect(select([rel], known: {'backend': 'weird'}).rejections.single.code, 'requires_unknown');
    });
  });

  group('artifact choice', () {
    test('no android artifact', () {
      final s = select([
        releaseJson(artifacts: [artifactJson(platform: 'linux', format: 'tar.gz')])
      ]);
      expect(s.rejections.single.code, 'no_artifact');
    });

    test('arch-specific artifact must match the device ABI', () {
      final rel = releaseJson(artifacts: [artifactJson(arch: 'x86_64')]);
      expect(select([rel], arch: 'arm64').candidate, isNull);
      expect(select([rel], arch: 'x86_64').candidate, isNotNull);
    });

    test('the exact arch beats an arch-independent artifact', () {
      final rel = releaseJson(artifacts: [
        artifactJson(arch: 'any', url: 'https://github.com/o/r/a.apk'),
        artifactJson(arch: 'arm64', url: 'https://github.com/o/r/b.apk'),
      ]);
      expect(select([rel], arch: 'arm64').candidate?.artifact.url, 'https://github.com/o/r/b.apk');
    });

    test('a non-apk artifact is refused', () {
      final rel = releaseJson(artifacts: [artifactJson(format: 'tar.gz')]);
      expect(select([rel]).rejections.single.code, 'bad_format');
    });
  });

  group('android versionCode', () {
    test('must be greater than the installed one', () {
      expect(select([releaseJson(versionCode: 10)]).rejections.single.code, 'version_code_not_higher');
      expect(select([releaseJson(versionCode: 9)]).rejections.single.code, 'version_code_not_higher');
      expect(select([releaseJson(versionCode: 11)]).candidate, isNotNull);
    });

    test('a missing version_code is refused', () {
      expect(select([releaseJson(versionCode: null)]).rejections.single.code, 'no_version_code');
    });
  });

  group('staged rollout', () {
    test('a device outside the percentage is held back, inside is offered', () {
      // bucket('d1','app','1.1.0','') is 54 (see vectors.json)
      expect(rolloutBucket('d1', 'app', '1.1.0', ''), 54);
      final held = select([releaseJson(percent: 54)]);
      expect(held.candidate, isNull);
      expect(held.rejections.single.code, 'rollout');
      expect(select([releaseJson(percent: 55)]).candidate, isNotNull);
      expect(select([releaseJson(percent: 0)]).candidate, isNull);
      expect(select([releaseJson(percent: 100)]).candidate, isNotNull);
    });
  });

  test('an invalid installed version offers nothing', () {
    final s = select([releaseJson()], installed: 'garbage');
    expect(s.candidate, isNull);
    expect(s.rejections.single.code, 'installed_unknown');
  });

  test('archFromAbi', () {
    expect(archFromAbi('arm64-v8a'), 'arm64');
    expect(archFromAbi('x86_64'), 'x86_64');
    expect(archFromAbi('armeabi-v7a'), 'arm');
  });
}
