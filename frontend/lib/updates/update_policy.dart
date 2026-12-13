/// Which release, if any, should the Android app move to? Pure functions: no I/O.
///
/// Port of `device/src/pai_update/policy.py` for the single component `app` on platform `android`. A release is
/// rejected (with a stable reason code) when it is not newer, is outside the followed channel, violates the pin /
/// max version, needs a newer updater, is known bad, depends on a component version this device does not know,
/// has no artifact for this platform/ABI, is not an Android upgrade (`version_code` must be greater than the
/// INSTALLED versionCode: Android refuses downgrades), or this device is not yet inside its staged-rollout
/// percentage. The newest release that survives is the candidate.
library;

import 'dart:convert';

import 'package:crypto/crypto.dart' as crypto;

import 'update_models.dart';
import 'update_version.dart';

const String kAppComponent = 'app';
const String kAndroidPlatform = 'android';

/// Stable 0..99 bucket for this device and release (the same device always gets the same answer).
///
/// `sha256("salt|device|component|version")`, first 4 bytes as a big-endian unsigned integer, mod 100.
int rolloutBucket(String device, String component, String version, String salt) {
  final bytes = crypto.sha256.convert(utf8.encode('$salt|$device|$component|$version')).bytes;
  // Multiplications instead of shifts: stays unsigned (and correct) even where `<<` is 32-bit signed (web).
  final n = bytes[0] * 16777216 + bytes[1] * 65536 + bytes[2] * 256 + bytes[3];
  return n % 100;
}

/// Maps an Android ABI name (`Build.SUPPORTED_ABIS`) to the `arch` strings used in manifests.
String archFromAbi(String abi) {
  switch (abi) {
    case 'arm64-v8a':
      return 'arm64';
    case 'x86_64':
      return 'x86_64';
    case 'armeabi-v7a':
      return 'arm';
    case 'x86':
      return 'x86';
    default:
      return abi;
  }
}

class UpdateRejection {
  const UpdateRejection(this.version, this.code, this.reason);

  final String version;
  final String code;
  final String reason;

  @override
  String toString() => '$version: $code ($reason)';
}

class UpdateCandidate {
  const UpdateCandidate({required this.release, required this.artifact, required this.installed});

  final ComponentRelease release;
  final Artifact artifact;
  final String installed;

  String get version => release.version;
}

class UpdateSelection {
  const UpdateSelection(this.candidate, this.rejections);

  final UpdateCandidate? candidate;
  final List<UpdateRejection> rejections;
}

/// -> (`code`, `reason`) when [release] needs a component version that is unknown or unsatisfied, else null.
(String, String)? requiresProblem(ComponentRelease release, Map<String, String?> known) {
  for (final entry in release.requires.entries) {
    final comp = entry.key, spec = entry.value;
    final have = known[comp];
    final parsed = parseVersion(have);
    if (have == null || parsed == null) {
      return ('requires_unknown', 'needs $comp $spec but its version is not known on this device');
    }
    final set = VersionSpecifierSet.tryParse(spec);
    if (set == null || !set.contains(parsed)) {
      return ('requires_unsatisfied', 'needs $comp $spec, found $have');
    }
  }
  return null;
}

/// Picks the newest acceptable release of [component] in [manifest] (already verified for [channel]).
///
/// [known] holds the versions of OTHER components (e.g. `backend`); the installed [component] version is added.
/// An unknown version blocks a release that requires it. [isBad] flags versions that must not be offered again.
UpdateSelection selectUpdate({
  required UpdateManifest manifest,
  required ReleaseChannel channel,
  required String installedVersion,
  required int installedVersionCode,
  required String arch,
  required String deviceId,
  Map<String, String?> known = const {},
  bool Function(String version)? isBad,
  String? pin,
  String? maxVersion,
  String component = kAppComponent,
  String platform = kAndroidPlatform,
  int updaterProtocol = kUpdaterProtocol,
}) {
  final rejections = <UpdateRejection>[];
  final current = parseVersion(installedVersion);
  if (current == null) {
    rejections.add(
      UpdateRejection(installedVersion, 'installed_unknown', 'the installed version is not a valid version'),
    );
    return UpdateSelection(null, rejections);
  }
  final knownAll = <String, String?>{...known, component: installedVersion};
  final max = maxVersion == null ? null : parseVersion(maxVersion);

  for (final release in manifest.releasesFor(component)) {
    // newest first: nothing newer follows
    if (!(release.parsedVersion > current)) break;

    void reject(String code, String reason) => rejections.add(UpdateRejection(release.version, code, reason));

    if (!channelAllows(channel, release.channel)) {
      reject('channel', '${release.channel.wire} release on the ${channel.wire} channel');
      continue;
    }
    if (pin != null && pin.isNotEmpty && release.version != pin) {
      reject('pinned', 'pinned to $pin');
      continue;
    }
    if (max != null && release.parsedVersion > max) {
      reject('above_max', 'above the allowed maximum $maxVersion');
      continue;
    }
    if (release.minUpdater > updaterProtocol) {
      reject('updater_too_old', 'needs updater protocol ${release.minUpdater}, have $updaterProtocol');
      continue;
    }
    if (isBad != null && isBad(release.version)) {
      reject('known_bad', 'an earlier install of this version failed');
      continue;
    }
    final problem = requiresProblem(release, knownAll);
    if (problem != null) {
      reject(problem.$1, problem.$2);
      continue;
    }
    final artifact = release.artifactFor(platform, arch);
    if (artifact == null) {
      reject('no_artifact', 'no artifact for $platform/$arch');
      continue;
    }
    if (artifact.format != 'apk') {
      reject('bad_format', 'the ${artifact.format} artifact is not an apk');
      continue;
    }
    final code = artifact.versionCode;
    if (code == null) {
      reject('no_version_code', 'the artifact does not declare an Android versionCode');
      continue;
    }
    if (code <= installedVersionCode) {
      reject(
        'version_code_not_higher',
        'versionCode $code is not greater than the installed $installedVersionCode (Android refuses downgrades)',
      );
      continue;
    }
    if (release.rollout.percent < 100 &&
        rolloutBucket(deviceId, component, release.version, release.rollout.salt) >= release.rollout.percent) {
      reject('rollout', 'staged rollout at ${release.rollout.percent}%, not this device yet');
      continue;
    }
    return UpdateSelection(
      UpdateCandidate(release: release, artifact: artifact, installed: installedVersion),
      rejections,
    );
  }
  return UpdateSelection(null, rejections);
}
