/// Error type of the update system. Pure Dart (no Flutter imports).
///
/// [code] is a stable machine-readable string; the verification codes are exactly the ones used by the Python
/// updater (`device/src/pai_update/errors.py`): `bad_manifest`, `bad_signature`, `no_trusted_keys`,
/// `manifest_expired`, `manifest_replay`, plus `download_failed` and `integrity_failed`.
class UpdateException implements Exception {
  const UpdateException(this.code, this.message);

  final String code;
  final String message;

  static const String badManifest = 'bad_manifest';
  static const String badSignature = 'bad_signature';
  static const String noTrustedKeys = 'no_trusted_keys';
  static const String manifestExpired = 'manifest_expired';
  static const String manifestReplay = 'manifest_replay';
  static const String downloadFailed = 'download_failed';
  static const String integrityFailed = 'integrity_failed';

  @override
  String toString() => 'UpdateException($code): $message';
}
