// Helpers shared by the update tests (not a test file itself).
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:ed25519_edwards/ed25519_edwards.dart' as ed;
import 'package:pai_mobile/updates/update_models.dart';
import 'package:pai_mobile/updates/update_verifier.dart';
import 'package:pai_mobile/updates/update_version.dart';

/// The PUBLIC test seed used by device/tests/update/gen_vectors.py. Never a real key.
final Uint8List testSeed = Uint8List.fromList(List<int>.generate(32, (i) => i));
final Uint8List otherSeed = Uint8List.fromList(List<int>.generate(32, (i) => i + 1));

Map<String, dynamic> loadVectors() =>
    jsonDecode(File('test/updates/vectors.json').readAsStringSync()) as Map<String, dynamic>;

class TestSigner {
  TestSigner._(this._key, this.keyId, this.publicB64);

  factory TestSigner.fromSeed(Uint8List seed) {
    final key = ed.newKeyFromSeed(seed);
    final pub = Uint8List.fromList(ed.public(key).bytes);
    return TestSigner._(key, keyIdOf(pub), base64.encode(pub));
  }

  final ed.PrivateKey _key;
  final String keyId;
  final String publicB64;

  Map<String, String> get trustedKeys => {keyId: publicB64};

  Map<String, String> sign(Uint8List payload) {
    final message = Uint8List.fromList([...utf8.encode(kUpdateDomain), ...payload]);
    return {'keyid': keyId, 'sig': base64.encode(ed.sign(_key, message))};
  }
}

Map<String, dynamic> artifactJson({
  String platform = 'android',
  String arch = 'any',
  String format = 'apk',
  String? url,
  String? sha256,
  int size = 1234,
  int? versionCode = 11,
}) =>
    {
      'platform': platform,
      'arch': arch,
      'format': format,
      'url': url ?? 'https://github.com/o/r/releases/download/app/pai.apk',
      'sha256': sha256 ?? 'ab' * 32,
      'size': size,
      if (versionCode != null) 'version_code': versionCode,
    };

Map<String, dynamic> releaseJson({
  String id = 'app',
  String version = '1.1.0',
  String? channel,
  int? versionCode = 11,
  Map<String, String>? requires,
  int percent = 100,
  String salt = '',
  int minUpdater = 1,
  List<Map<String, dynamic>>? artifacts,
}) =>
    {
      'id': id,
      'version': version,
      'channel': channel ?? releaseChannel(version).wire,
      'min_updater': minUpdater,
      if (requires != null) 'requires': requires,
      'rollout': {'percent': percent, 'salt': salt},
      'artifacts': artifacts ?? [artifactJson(versionCode: versionCode)],
    };

Map<String, dynamic> manifestJson({
  String channel = 'stable',
  int sequence = 7,
  int schemaVersion = 1,
  String generatedAt = '2026-12-04T11:00:00Z',
  String expiresAt = '2027-01-03T11:00:00Z',
  List<Map<String, dynamic>>? components,
}) =>
    {
      'schema_version': schemaVersion,
      'channel': channel,
      'sequence': sequence,
      'generated_at': generatedAt,
      'expires_at': expiresAt,
      'repository': 'o/r',
      'components': components ?? [releaseJson()],
    };

Uint8List signedEnvelope(Map<String, dynamic> manifest, List<TestSigner> signers) {
  final payload = Uint8List.fromList(utf8.encode(jsonEncode(manifest)));
  return Uint8List.fromList(utf8.encode(jsonEncode({
    'format': kEnvelopeFormat,
    'payload': base64.encode(payload),
    'signatures': [for (final s in signers) s.sign(payload)],
  })));
}

UpdateManifest parsedManifest(Map<String, dynamic> manifest) => UpdateManifest.fromJson(manifest);
