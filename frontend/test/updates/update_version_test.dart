import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/updates/update_version.dart';

void main() {
  group('parseVersion', () {
    test('accepts the forms used in tags', () {
      for (final v in [
        '1.3.0',
        'v1.3.0',
        '1.3.0-beta.1',
        '1.3.0rc2',
        '1.3.0-dev.20261204',
        '1.3.0a1',
        '1.3.0.dev4',
        '1.3.0b1.dev3',
        '1.2.0.post1',
        '1!2.0',
        '1.0+local.1',
      ]) {
        expect(parseVersion(v), isNotNull, reason: v);
      }
    });

    test('rejects garbage', () {
      for (final v in ['', 'abc', '1..2', '1.0-', 'latest', '1.0.0.0.x']) {
        expect(parseVersion(v), isNull, reason: v);
      }
      expect(parseVersion(null), isNull);
      expect(() => requireVersion('nope'), throwsFormatException);
    });
  });

  group('ordering', () {
    test('dev < alpha < beta < rc < final < post', () {
      final order = ['1.0.dev1', '1.0a1', '1.0b1', '1.0rc1', '1.0', '1.0.post1', '1.0.1'];
      for (var i = 0; i < order.length; i++) {
        for (var j = 0; j < order.length; j++) {
          expect(compareVersions(order[i], order[j]), i.compareTo(j), reason: '${order[i]} vs ${order[j]}');
        }
      }
    });

    test('trailing zeros are equal; numeric not lexical', () {
      expect(compareVersions('1.0', '1.0.0'), 0);
      expect(compareVersions('1.10.0', '1.9.0'), 1);
      expect(compareVersions('1!0.1', '2.0'), 1);
    });

    test('isNewer needs two valid versions', () {
      expect(isNewer('1.1.0', '1.0.0'), isTrue);
      expect(isNewer('1.0.0', '1.0.0'), isFalse);
      expect(isNewer('x', '1.0.0'), isFalse);
      expect(isNewer('1.1.0', null), isFalse);
    });
  });

  group('channels', () {
    test('derived from the version', () {
      expect(releaseChannel('1.2.0'), ReleaseChannel.stable);
      expect(releaseChannel('1.2.0.post1'), ReleaseChannel.stable);
      expect(releaseChannel('1.2.0b2'), ReleaseChannel.beta);
      expect(releaseChannel('1.2.0rc1'), ReleaseChannel.beta);
      expect(releaseChannel('1.2.0a1'), ReleaseChannel.dev);
      expect(releaseChannel('1.2.0.dev1'), ReleaseChannel.dev);
      expect(releaseChannel('1.2.0b1.dev3'), ReleaseChannel.dev);
    });

    test('a client sees releases at or below its own rank', () {
      expect(channelAllows(ReleaseChannel.stable, ReleaseChannel.stable), isTrue);
      expect(channelAllows(ReleaseChannel.stable, ReleaseChannel.beta), isFalse);
      expect(channelAllows(ReleaseChannel.beta, ReleaseChannel.stable), isTrue);
      expect(channelAllows(ReleaseChannel.beta, ReleaseChannel.dev), isFalse);
      expect(channelAllows(ReleaseChannel.dev, ReleaseChannel.beta), isTrue);
    });
  });

  group('specifiers', () {
    bool ok(String spec, String v) => VersionSpecifierSet.tryParse(spec)!.contains(requireVersion(v));

    test('basic operators', () {
      expect(ok('>=1.0.0', '1.0.0'), isTrue);
      expect(ok('>=1.0.0', '0.9'), isFalse);
      expect(ok('>=1.0,<2', '1.5'), isTrue);
      expect(ok('>=1.0,<2', '2.0'), isFalse);
      expect(ok('==1.2.*', '1.2.7'), isTrue);
      expect(ok('==1.2.*', '1.3.0'), isFalse);
      expect(ok('!=1.3.1', '1.3.1'), isFalse);
      expect(ok('~=1.4', '1.9'), isTrue);
      expect(ok('~=1.4', '2.0'), isFalse);
      expect(ok('~=1.4.2', '1.4.9'), isTrue);
      expect(ok('~=1.4.2', '1.5.0'), isFalse);
      expect(ok('', '9.9'), isTrue);
    });

    test('PEP 440 exclusions for < and >', () {
      expect(ok('<2.0', '2.0rc1'), isFalse); // a pre-release of the bound is not "below" it
      expect(ok('>1.0', '1.0.post1'), isFalse);
    });

    test('invalid specifiers', () {
      for (final s in ['>=', 'abc', '>=1.0,,<2', '~=1', '>=1.0.*', '===1.0']) {
        expect(VersionSpecifierSet.tryParse(s), isNull, reason: s);
      }
    });
  });
}
