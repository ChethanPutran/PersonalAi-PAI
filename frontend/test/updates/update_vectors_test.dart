// Cross-language vectors: produced by the Python updater (device/tests/update/gen_vectors.py) with a TEST key.
// Dart must reproduce every outcome.
import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/updates/update_errors.dart';
import 'package:pai_mobile/updates/update_policy.dart';
import 'package:pai_mobile/updates/update_verifier.dart';
import 'package:pai_mobile/updates/update_version.dart';

import 'test_support.dart';

void main() {
  final vectors = loadVectors();
  final keys = Map<String, String>.from(vectors['public_keys'] as Map);

  test('domain prefix equals the Python one', () {
    expect(kUpdateDomain, vectors['domain']);
  });

  test('Dart derives the same public key and key id from the test seed', () {
    final signer = TestSigner.fromSeed(testSeed);
    expect(signer.trustedKeys, keys);
  });

  group('verification cases', () {
    for (final raw in vectors['cases'] as List<dynamic>) {
      final c = raw as Map<String, dynamic>;
      test(c['name'] as String, () {
        final trust = TrustStore(keys);
        final bytes = Uint8List.fromList(utf8.encode(jsonEncode(c['envelope'])));
        final expected = c['expect'] as Map<String, dynamic>;
        final channel = ReleaseChannel.parse(c['channel'])!;
        final now = DateTime.parse(c['now'] as String);
        final last = c['last_sequence'] as int;

        if (expected['ok'] == true) {
          final m = verifyManifest(bytes, trust, expectedChannel: channel, now: now, lastSequence: last);
          expect(m.sequence, expected['sequence']);
          final comps = expected['components'] as List<dynamic>;
          expect(m.components.length, comps.length);
          for (var i = 0; i < comps.length; i++) {
            final e = comps[i] as Map<String, dynamic>;
            expect(m.components[i].id, e['id']);
            expect(m.components[i].version, e['version']);
            expect(m.components[i].channel.wire, e['channel']);
          }
        } else {
          expect(
            () => verifyManifest(bytes, trust, expectedChannel: channel, now: now, lastSequence: last),
            throwsA(isA<UpdateException>().having((e) => e.code, 'code', expected['error'])),
          );
        }
      });
    }
  });

  group('version -> channel', () {
    for (final raw in vectors['channels'] as List<dynamic>) {
      final row = raw as Map<String, dynamic>;
      test('${row['version']} is ${row['channel']}', () {
        expect(releaseChannel(row['version'] as String).wire, row['channel']);
      });
    }
  });

  group('version comparison', () {
    for (final raw in vectors['compare'] as List<dynamic>) {
      final row = raw as List<dynamic>;
      test('${row[0]} vs ${row[1]} = ${row[2]}', () {
        expect(compareVersions(row[0] as String, row[1] as String), row[2]);
      });
    }
  });

  group('rollout buckets', () {
    for (final raw in vectors['rollout'] as List<dynamic>) {
      final r = raw as Map<String, dynamic>;
      test('${r['device']}|${r['component']}|${r['version']}', () {
        expect(
          rolloutBucket(r['device'] as String, r['component'] as String, r['version'] as String, r['salt'] as String),
          r['bucket'],
        );
      });
    }
  });
}
