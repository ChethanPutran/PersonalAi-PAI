import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/updates/trusted_keys.dart';
import 'package:pai_mobile/updates/update_errors.dart';
import 'package:pai_mobile/updates/update_verifier.dart';
import 'package:pai_mobile/updates/update_version.dart';

import 'test_support.dart';

final DateTime now = DateTime.utc(2026, 12, 4, 12);

Matcher failsWith(String code) => throwsA(isA<UpdateException>().having((e) => e.code, 'code', code));

Uint8List verifyWith(TrustStore trust, Uint8List raw, {int last = 0, ReleaseChannel ch = ReleaseChannel.stable}) =>
    Uint8List.fromList(
      utf8.encode(verifyManifest(raw, trust, expectedChannel: ch, now: now, lastSequence: last).sequence.toString()),
    );

void main() {
  final a = TestSigner.fromSeed(testSeed);
  final b = TestSigner.fromSeed(otherSeed);

  test('the shipped key list is a valid trust store (every key id matches its key)', () {
    expect(kTrustedUpdateKeys, isNotEmpty);
    expect(() => TrustStore(kTrustedUpdateKeys), returnsNormally);
  });

  test('with no trusted keys every update is refused with no_trusted_keys', () {
    final raw = signedEnvelope(manifestJson(), [a]);
    expect(
      () => verifyManifest(raw, TrustStore(const {}), expectedChannel: ReleaseChannel.stable, now: now),
      failsWith(UpdateException.noTrustedKeys),
    );
  });

  test('a manifest signed by a key that is not shipped is refused', () {
    final raw = signedEnvelope(manifestJson(), [a]);
    expect(
      () => verifyManifest(raw, TrustStore(kTrustedUpdateKeys), expectedChannel: ReleaseChannel.stable, now: now),
      throwsA(isA<UpdateException>()),
    );
  });

  test('a valid signed manifest verifies', () {
    final raw = signedEnvelope(manifestJson(), [a]);
    expect(utf8.decode(verifyWith(TrustStore(a.trustedKeys), raw)), '7');
  });

  test('TrustStore rejects a key id that does not match its key', () {
    expect(() => TrustStore({'0000000000000000': a.publicB64}), throwsArgumentError);
  });

  test('threshold counts DISTINCT keys: the same signature twice is one', () {
    final trust = TrustStore({...a.trustedKeys, ...b.trustedKeys}, threshold: 2);
    final payload = Uint8List.fromList(utf8.encode(jsonEncode(manifestJson())));
    Uint8List env(List<Map<String, String>> sigs) => Uint8List.fromList(
      utf8.encode(
        jsonEncode({'format': 'pai-update-envelope/1', 'payload': base64.encode(payload), 'signatures': sigs}),
      ),
    );
    expect(() => verifyWith(trust, env([a.sign(payload), a.sign(payload)])), failsWith(UpdateException.badSignature));
    expect(() => verifyWith(trust, env([a.sign(payload)])), failsWith(UpdateException.badSignature));
    expect(verifyWith(trust, env([a.sign(payload), b.sign(payload)])), isNotEmpty);
  });

  test('a revoked key no longer counts', () {
    final trust = TrustStore({...a.trustedKeys, ...b.trustedKeys}, revoked: [a.keyId]);
    expect(() => verifyWith(trust, signedEnvelope(manifestJson(), [a])), failsWith(UpdateException.badSignature));
    expect(verifyWith(trust, signedEnvelope(manifestJson(), [b])), isNotEmpty);
  });

  test('if every key is revoked the store is empty (fail closed)', () {
    final trust = TrustStore(a.trustedKeys, revoked: [a.keyId]);
    expect(trust.isEmpty, isTrue);
    expect(() => verifyWith(trust, signedEnvelope(manifestJson(), [a])), failsWith(UpdateException.noTrustedKeys));
  });

  test('oversized input is refused before parsing', () {
    expect(
      () => verifyManifest(
        Uint8List(kMaxEnvelopeBytes + 1),
        TrustStore(a.trustedKeys),
        expectedChannel: ReleaseChannel.stable,
        now: now,
      ),
      failsWith(UpdateException.badManifest),
    );
  });

  test('the payload is not parsed before the signature: unsigned garbage payload is bad_signature', () {
    final raw = Uint8List.fromList(
      utf8.encode(
        jsonEncode({
          'format': 'pai-update-envelope/1',
          'payload': base64.encode(utf8.encode('this is not json')),
          'signatures': <Object>[],
        }),
      ),
    );
    expect(() => verifyWith(TrustStore(a.trustedKeys), raw), failsWith(UpdateException.badSignature));
  });

  test('a signed payload that is not JSON is bad_manifest', () {
    final payload = Uint8List.fromList(utf8.encode('not json'));
    final raw = Uint8List.fromList(
      utf8.encode(
        jsonEncode({
          'format': 'pai-update-envelope/1',
          'payload': base64.encode(payload),
          'signatures': [a.sign(payload)],
        }),
      ),
    );
    expect(() => verifyWith(TrustStore(a.trustedKeys), raw), failsWith(UpdateException.badManifest));
  });

  test('wrong envelope format and bad base64 are bad_manifest', () {
    expect(
      () => verifyWith(
        TrustStore(a.trustedKeys),
        Uint8List.fromList(utf8.encode(jsonEncode({'format': 'other/1', 'payload': 'AAAA', 'signatures': <Object>[]}))),
      ),
      failsWith(UpdateException.badManifest),
    );
    expect(
      () => verifyWith(
        TrustStore(a.trustedKeys),
        Uint8List.fromList(
          utf8.encode(jsonEncode({'format': 'pai-update-envelope/1', 'payload': '***', 'signatures': <Object>[]})),
        ),
      ),
      failsWith(UpdateException.badManifest),
    );
  });

  group('signed but invalid manifests are bad_manifest', () {
    final trust = TrustStore(a.trustedKeys);
    void expectBad(Map<String, dynamic> m) =>
        expect(() => verifyWith(trust, signedEnvelope(m, [a])), failsWith(UpdateException.badManifest));

    test('http artifact url', () {
      expectBad(
        manifestJson(
          components: [
            releaseJson(artifacts: [artifactJson(url: 'http://github.com/o/r/pai.apk')]),
          ],
        ),
      );
    });
    test('bad sha256', () {
      expectBad(
        manifestJson(
          components: [
            releaseJson(artifacts: [artifactJson(sha256: 'AB' * 32)]),
          ],
        ),
      );
      expectBad(
        manifestJson(
          components: [
            releaseJson(artifacts: [artifactJson(sha256: 'ab' * 31)]),
          ],
        ),
      );
    });
    test('non-positive size', () {
      expectBad(
        manifestJson(
          components: [
            releaseJson(artifacts: [artifactJson(size: 0)]),
          ],
        ),
      );
    });
    test('bad component id', () {
      expectBad(manifestJson(components: [releaseJson(id: 'Not Valid')]));
    });
    test('channel label that disagrees with the version', () {
      expectBad(
        manifestJson(
          components: [releaseJson(version: '1.2.0b1', channel: 'stable')],
        ),
      );
    });
    test('bad version, bad specifier, sequence 0, expiry before generation', () {
      expectBad(
        manifestJson(
          components: [releaseJson(version: 'nope', channel: 'stable')],
        ),
      );
      expectBad(
        manifestJson(
          components: [
            releaseJson(requires: {'backend': 'not a spec'}),
          ],
        ),
      );
      expectBad(manifestJson(sequence: 0));
      expectBad(manifestJson(expiresAt: '2026-12-04T10:00:00Z'));
    });
  });

  test('unknown fields are ignored (forward compatible)', () {
    final m = manifestJson()..['new_field'] = {'x': 1};
    (m['components'] as List<dynamic>)[0]['also_new'] = true;
    expect(utf8.decode(verifyWith(TrustStore(a.trustedKeys), signedEnvelope(m, [a]))), '7');
  });

  test('timestamps without a zone are UTC, not local time', () {
    final m = manifestJson(generatedAt: '2026-12-04T11:00:00', expiresAt: '2026-12-04T12:00:01');
    // expires 1 s after `now` (12:00:00Z) only if read as UTC
    expect(utf8.decode(verifyWith(TrustStore(a.trustedKeys), signedEnvelope(m, [a]))), '7');
  });

  test('expiry and replay boundaries', () {
    final trust = TrustStore(a.trustedKeys);
    expect(
      () => verifyWith(trust, signedEnvelope(manifestJson(expiresAt: '2026-12-04T11:59:59Z'), [a])),
      failsWith(UpdateException.manifestExpired),
    );
    expect(utf8.decode(verifyWith(trust, signedEnvelope(manifestJson(sequence: 7), [a]), last: 7)), '7');
    expect(
      () => verifyWith(trust, signedEnvelope(manifestJson(sequence: 6), [a]), last: 7),
      failsWith(UpdateException.manifestReplay),
    );
  });
}
