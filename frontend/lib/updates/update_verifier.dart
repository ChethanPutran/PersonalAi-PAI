/// Ed25519 verification of signed update manifests.
///
/// Port of `device/src/pai_update/crypto.py`. The signature covers `DOMAIN + payload bytes`, and nothing in the
/// payload is looked at before the signature is proven. Check order (identical to Python):
///
///   1. size cap  2. envelope parse  3. trust store not empty  4. envelope format  5. payload base64
///   6. signatures (threshold of DISTINCT trusted, non-revoked keys)  7. payload JSON + schema_version
///   8. manifest validation  9. channel confusion  10. expiry  11. sequence replay
///
/// Pure Dart (package `ed25519_edwards`, `crypto`).
library;

import 'dart:convert';
import 'dart:typed_data';

import 'package:crypto/crypto.dart' as crypto;
import 'package:ed25519_edwards/ed25519_edwards.dart' as ed;

import 'update_errors.dart';
import 'update_models.dart';
import 'update_version.dart';

/// Domain prefix of every signature (`crypto.DOMAIN`); stops a signature made for something else being replayed.
const String kUpdateDomain = 'pai-update-manifest/v1\n';
const int kMaxEnvelopeBytes = 4 * 1024 * 1024;
const int kClockSkewSeconds = 24 * 3600; // declared by the Python side; expiry itself is compared exactly

final RegExp _b64Strict = RegExp(r'^[A-Za-z0-9+/]*={0,2}$');

/// Strict standard base64 (like Python's `b64decode(validate=True)`): alphabet, padding and length are checked.
Uint8List _b64d(String value, String what) {
  if (value.length % 4 != 0 || !_b64Strict.hasMatch(value)) {
    throw UpdateException(UpdateException.badManifest, '$what is not valid base64');
  }
  try {
    return Uint8List.fromList(base64.decode(value));
  } on FormatException {
    throw UpdateException(UpdateException.badManifest, '$what is not valid base64');
  }
}

String _hex(List<int> bytes) {
  final b = StringBuffer();
  for (final x in bytes) {
    b.write(x.toRadixString(16).padLeft(2, '0'));
  }
  return b.toString();
}

/// First 16 hex characters of sha256(public key bytes).
String keyIdOf(List<int> publicRaw) => _hex(crypto.sha256.convert(publicRaw).bytes).substring(0, 16);

/// Public keys a client trusts. [keys] maps key id -> base64 raw 32-byte Ed25519 public key.
class TrustStore {
  TrustStore(Map<String, String> keys, {Iterable<String> revoked = const [], this.threshold = 1})
    : revoked = Set<String>.unmodifiable(revoked) {
    if (threshold < 1) throw ArgumentError('threshold must be at least 1');
    keys.forEach((kid, b64) {
      final Uint8List raw;
      try {
        raw = _b64d(b64, 'public key $kid');
      } on UpdateException catch (e) {
        throw ArgumentError(e.message);
      }
      if (raw.length != 32) throw ArgumentError('public key $kid must be 32 bytes');
      if (keyIdOf(raw) != kid) {
        throw ArgumentError('key id $kid does not match its public key (expected ${keyIdOf(raw)})');
      }
      _keys[kid] = raw;
    });
  }

  final int threshold;
  final Set<String> revoked;
  final Map<String, Uint8List> _keys = {};

  List<String> get keyIds => ([
    for (final k in _keys.keys)
      if (!revoked.contains(k)) k,
  ])..sort();

  bool get isEmpty => keyIds.isEmpty;

  /// Returns the payload bytes if enough trusted keys signed them, otherwise throws [UpdateException].
  Uint8List verify(Envelope envelope) {
    if (isEmpty) {
      throw const UpdateException(
        UpdateException.noTrustedKeys,
        'no trusted update key is configured; refusing to install anything',
      );
    }
    if (envelope.format != kEnvelopeFormat) {
      throw UpdateException(UpdateException.badManifest, 'unsupported envelope format "${envelope.format}"');
    }
    final payload = _b64d(envelope.payload, 'payload');
    final message = Uint8List.fromList([...utf8.encode(kUpdateDomain), ...payload]);
    final good = <String>{};
    for (final sig in envelope.signatures) {
      final key = _keys[sig.keyid];
      if (key == null || revoked.contains(sig.keyid)) continue;
      final Uint8List sigBytes;
      try {
        sigBytes = _b64d(sig.sig, 'signature');
      } on UpdateException {
        continue;
      }
      if (sigBytes.length != 64) continue;
      bool ok;
      try {
        ok = ed.verify(ed.PublicKey(key), message, sigBytes);
      } catch (_) {
        ok = false;
      }
      if (ok) good.add(sig.keyid);
    }
    if (good.length < threshold) {
      throw UpdateException(
        UpdateException.badSignature,
        'manifest is signed by ${good.length} trusted key(s); $threshold required',
      );
    }
    return payload;
  }
}

/// Parses and authenticates one channel file. Throws [UpdateException] with one of the stable codes.
UpdateManifest verifyManifest(
  Uint8List raw,
  TrustStore trust, {
  required ReleaseChannel expectedChannel,
  DateTime? now,
  int lastSequence = 0,
}) {
  if (raw.length > kMaxEnvelopeBytes) {
    throw const UpdateException(UpdateException.badManifest, 'manifest is too large');
  }

  final Envelope envelope;
  try {
    envelope = Envelope.fromJson(jsonDecode(utf8.decode(raw)));
  } on FormatException catch (e) {
    throw UpdateException(UpdateException.badManifest, 'manifest envelope is malformed: ${e.message}');
  }

  final payload = trust.verify(envelope); // authenticity first

  final Object? head;
  try {
    head = jsonDecode(utf8.decode(payload));
  } on FormatException {
    throw const UpdateException(UpdateException.badManifest, 'manifest payload is not JSON');
  }
  if (head is! Map || head['schema_version'] is! int) {
    throw const UpdateException(UpdateException.badManifest, 'manifest has no schema_version');
  }
  final schema = head['schema_version'] as int;
  if (schema > kSchemaVersion) {
    throw UpdateException(
      UpdateException.badManifest,
      'manifest schema $schema is newer than this updater understands ($kSchemaVersion); '
      'update the updater first',
    );
  }

  final UpdateManifest manifest;
  try {
    manifest = UpdateManifest.fromJson(head);
  } on FormatException catch (e) {
    throw UpdateException(UpdateException.badManifest, 'manifest is invalid: ${e.message}');
  }

  if (manifest.channel != expectedChannel) {
    // channel confusion
    throw UpdateException(
      UpdateException.badManifest,
      'this is the ${manifest.channel.wire} manifest, expected ${expectedChannel.wire}',
    );
  }
  final at = (now ?? DateTime.now()).toUtc();
  if (manifest.expiresAt.isBefore(at)) {
    throw UpdateException(
      UpdateException.manifestExpired,
      'manifest expired at ${manifest.expiresAt.toIso8601String()}',
    );
  }
  if (manifest.sequence < lastSequence) {
    throw UpdateException(
      UpdateException.manifestReplay,
      'manifest sequence ${manifest.sequence} is older than the last one seen ($lastSequence)',
    );
  }
  return manifest;
}
