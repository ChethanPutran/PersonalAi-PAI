/// The signed update manifest: wire models and their validation.
///
/// Port of `device/src/pai_update/models.py`, with the same rules (https url, 64-hex sha256, positive size,
/// component id regex, a release's channel must be the one its version says). Unknown fields are ignored so a newer
/// publisher can add information; `schema_version` announces incompatible changes. Pure Dart.
///
/// Parsing errors are thrown as [FormatException]; `update_verifier.dart` turns them into `bad_manifest`.
library;

import 'update_version.dart';

const int kSchemaVersion = 1; // payload schema this code understands
const int kUpdaterProtocol = 1; // what a release's `min_updater` is compared with
const String kEnvelopeFormat = 'pai-update-envelope/1';

final RegExp kComponentId = RegExp(r'^(app|backend|agent|(plugin|service):[a-z0-9][a-z0-9._-]{0,63})$');
final RegExp kSha256Hex = RegExp(r'^[0-9a-f]{64}$');
final RegExp kOciDigest = RegExp(r'^sha256:[0-9a-f]{64}$');

const Set<String> kArtifactFormats = {'apk', 'tar.gz', 'wheel', 'oci', 'registry.tar.gz'};

// ---- small typed readers over decoded JSON --------------------------------------------------------------------

Map<String, dynamic> _asMap(Object? v, String what) {
  if (v is Map<String, dynamic>) return v;
  if (v is Map) return Map<String, dynamic>.from(v);
  throw FormatException('$what must be an object');
}

String _reqStr(Map<String, dynamic> m, String key) {
  final v = m[key];
  if (v is String) return v;
  throw FormatException('"$key" must be a string');
}

String _optStr(Map<String, dynamic> m, String key, String fallback) {
  final v = m[key];
  if (v == null) return fallback;
  if (v is String) return v;
  throw FormatException('"$key" must be a string');
}

String? _nullableStr(Map<String, dynamic> m, String key) {
  final v = m[key];
  if (v == null) return null;
  if (v is String) return v;
  throw FormatException('"$key" must be a string');
}

int _asInt(Object? v, String key) {
  if (v is int) return v;
  if (v is double && v == v.truncateToDouble()) return v.toInt();
  throw FormatException('"$key" must be an integer');
}

int _reqInt(Map<String, dynamic> m, String key) {
  if (!m.containsKey(key) || m[key] == null) throw FormatException('"$key" is required');
  return _asInt(m[key], key);
}

int _optInt(Map<String, dynamic> m, String key, int fallback) =>
    m[key] == null ? fallback : _asInt(m[key], key);

int? _nullableInt(Map<String, dynamic> m, String key) => m[key] == null ? null : _asInt(m[key], key);

List<String> _strList(Map<String, dynamic> m, String key) {
  final v = m[key];
  if (v == null) return const [];
  if (v is! List) throw FormatException('"$key" must be a list');
  return [
    for (final e in v)
      if (e is String) e else throw FormatException('"$key" must contain only strings'),
  ];
}

final RegExp _zoneSuffix = RegExp(r'(Z|[+-]\d{2}(:?\d{2})?)$', caseSensitive: false);

/// ISO-8601 -> UTC. A timestamp without a zone is UTC (as in the Python models), never local time.
DateTime parseWireTime(Object? value, String key) {
  if (value is! String || value.isEmpty) throw FormatException('"$key" must be a timestamp');
  var s = value.trim();
  final t = s.indexOf(RegExp(r'[Tt ]'));
  if (t < 0) {
    s = '${s}T00:00:00Z';
  } else if (!_zoneSuffix.hasMatch(s.substring(t + 1))) {
    s = '${s}Z';
  }
  final parsed = DateTime.tryParse(s);
  if (parsed == null) throw FormatException('"$key" is not a valid timestamp: "$value"');
  return parsed.toUtc();
}

// ---- envelope -------------------------------------------------------------------------------------------------

class EnvelopeSignature {
  const EnvelopeSignature({required this.keyid, required this.sig});

  final String keyid;
  final String sig; // base64 Ed25519 signature

  factory EnvelopeSignature.fromJson(Object? json) {
    final m = _asMap(json, 'signature');
    return EnvelopeSignature(keyid: _reqStr(m, 'keyid'), sig: _reqStr(m, 'sig'));
  }
}

/// `{"format": "pai-update-envelope/1", "payload": "<base64 manifest JSON>", "signatures": [{keyid, sig}]}`.
class Envelope {
  const Envelope({required this.format, required this.payload, required this.signatures});

  final String format;
  final String payload; // base64 of the manifest JSON bytes
  final List<EnvelopeSignature> signatures;

  factory Envelope.fromJson(Object? json) {
    final m = _asMap(json, 'envelope');
    final sigs = m['signatures'];
    if (sigs != null && sigs is! List) throw const FormatException('"signatures" must be a list');
    return Envelope(
      format: _reqStr(m, 'format'),
      payload: _reqStr(m, 'payload'),
      signatures: [
        for (final s in (sigs as List<dynamic>? ?? const <dynamic>[])) EnvelopeSignature.fromJson(s),
      ],
    );
  }
}

// ---- artifacts and releases -----------------------------------------------------------------------------------

class Artifact {
  const Artifact({
    required this.platform,
    required this.arch,
    required this.format,
    required this.url,
    required this.sha256,
    required this.size,
    this.image,
    this.digest,
    this.versionCode,
  });

  final String platform; // android | linux | macos | windows | any | docker
  final String arch; // any | x86_64 | arm64
  final String format;
  final String url;
  final String sha256;
  final int size;
  final String? image;
  final String? digest;
  final int? versionCode; // android versionCode

  factory Artifact.fromJson(Object? json) {
    final m = _asMap(json, 'artifact');
    final format = _reqStr(m, 'format');
    if (!kArtifactFormats.contains(format)) throw FormatException('unknown artifact format "$format"');
    final a = Artifact(
      platform: _reqStr(m, 'platform'),
      arch: _optStr(m, 'arch', 'any'),
      format: format,
      url: _optStr(m, 'url', ''),
      sha256: _optStr(m, 'sha256', ''),
      size: _optInt(m, 'size', 0),
      image: _nullableStr(m, 'image'),
      digest: _nullableStr(m, 'digest'),
      versionCode: _nullableInt(m, 'version_code'),
    );
    if (a.format == 'oci') {
      if (a.image == null || a.image!.isEmpty || a.digest == null || !kOciDigest.hasMatch(a.digest!)) {
        throw const FormatException('an oci artifact needs `image` and a `digest` like sha256:<64 hex>');
      }
      return a;
    }
    if (!a.url.startsWith('https://')) throw const FormatException('artifact url must be https://');
    if (!kSha256Hex.hasMatch(a.sha256)) {
      throw const FormatException('artifact sha256 must be 64 lowercase hex characters');
    }
    if (a.size <= 0) throw const FormatException('artifact size must be positive');
    return a;
  }

  bool matches(String platform, String arch) =>
      (this.platform == platform || this.platform == 'any') && (this.arch == arch || this.arch == 'any');
}

class Changelog {
  const Changelog({this.summary = '', this.features = const [], this.fixes = const [], this.breaking = const []});

  final String summary;
  final List<String> features;
  final List<String> fixes;
  final List<String> breaking;

  bool get isEmpty => summary.isEmpty && features.isEmpty && fixes.isEmpty && breaking.isEmpty;

  factory Changelog.fromJson(Object? json) {
    if (json == null) return const Changelog();
    final m = _asMap(json, 'changelog');
    return Changelog(
      summary: _optStr(m, 'summary', ''),
      features: _strList(m, 'features'),
      fixes: _strList(m, 'fixes'),
      breaking: _strList(m, 'breaking'),
    );
  }
}

class Rollout {
  const Rollout({this.percent = 100, this.salt = ''});

  final int percent; // 0..100
  final String salt;

  factory Rollout.fromJson(Object? json) {
    if (json == null) return const Rollout();
    final m = _asMap(json, 'rollout');
    final p = _optInt(m, 'percent', 100);
    if (p < 0 || p > 100) throw const FormatException('rollout.percent must be between 0 and 100');
    return Rollout(percent: p, salt: _optStr(m, 'salt', ''));
  }
}

class ComponentRelease {
  ComponentRelease({
    required this.id,
    required this.version,
    required this.channel,
    this.releasedAt,
    this.minUpdater = 1,
    this.requires = const {},
    this.rollout = const Rollout(),
    this.restart = 'required',
    this.changelog = const Changelog(),
    this.artifacts = const [],
  });

  final String id;
  final String version;
  final ReleaseChannel channel;
  final DateTime? releasedAt;
  final int minUpdater;
  final Map<String, String> requires; // component id -> PEP 440 specifier
  final Rollout rollout;
  final String restart; // required | none
  final Changelog changelog;
  final List<Artifact> artifacts;

  PepVersion get parsedVersion => requireVersion(version);

  factory ComponentRelease.fromJson(Object? json) {
    final m = _asMap(json, 'component release');
    final id = _reqStr(m, 'id');
    if (!kComponentId.hasMatch(id)) throw FormatException('bad component id: "$id"');
    final version = _reqStr(m, 'version');
    final parsed = parseVersion(version);
    if (parsed == null) throw FormatException('not a valid version: "$version"');
    final channel = ReleaseChannel.parse(m['channel']);
    if (channel == null) throw FormatException('unknown channel: ${m['channel']}');

    final requires = <String, String>{};
    final rawReq = m['requires'];
    if (rawReq != null) {
      if (rawReq is! Map) throw const FormatException('"requires" must be an object');
      rawReq.forEach((comp, spec) {
        if (comp is! String || !kComponentId.hasMatch(comp)) {
          throw FormatException('bad component id in requires: "$comp"');
        }
        if (spec is! String || VersionSpecifierSet.tryParse(spec) == null) {
          throw FormatException('bad version specifier for $comp: "$spec"');
        }
        requires[comp] = spec;
      });
    }

    final restart = _optStr(m, 'restart', 'required');
    if (restart != 'required' && restart != 'none') throw FormatException('bad restart value "$restart"');

    final rawArtifacts = m['artifacts'];
    if (rawArtifacts != null && rawArtifacts is! List) throw const FormatException('"artifacts" must be a list');

    final release = ComponentRelease(
      id: id,
      version: version,
      channel: channel,
      releasedAt: m['released_at'] == null ? null : parseWireTime(m['released_at'], 'released_at'),
      minUpdater: _optInt(m, 'min_updater', 1),
      requires: requires,
      rollout: Rollout.fromJson(m['rollout']),
      restart: restart,
      changelog: Changelog.fromJson(m['changelog']),
      artifacts: [
        for (final a in (rawArtifacts as List<dynamic>? ?? const <dynamic>[])) Artifact.fromJson(a),
      ],
    );
    final derived = releaseChannel(version);
    if (derived != channel) {
      throw FormatException(
          '$id $version is labelled ${channel.wire} but its version says ${derived.wire}');
    }
    return release;
  }

  /// Most specific artifact first: exact platform+arch, then arch-independent, then platform-independent.
  Artifact? artifactFor(String platform, String arch) {
    Artifact? best;
    var bestScore = -1;
    for (final a in artifacts) {
      if (!a.matches(platform, arch)) continue;
      final score = (a.platform == platform ? 2 : 0) + (a.arch == arch ? 1 : 0);
      if (score > bestScore) {
        best = a;
        bestScore = score;
      }
    }
    return best;
  }
}

class UpdateManifest {
  const UpdateManifest({
    required this.schemaVersion,
    required this.channel,
    required this.sequence,
    required this.generatedAt,
    required this.expiresAt,
    this.repository = '',
    this.components = const [],
  });

  final int schemaVersion;
  final ReleaseChannel channel;
  final int sequence; // strictly increases with every published manifest of a channel
  final DateTime generatedAt;
  final DateTime expiresAt;
  final String repository;
  final List<ComponentRelease> components;

  factory UpdateManifest.fromJson(Object? json) {
    final m = _asMap(json, 'manifest');
    final channel = ReleaseChannel.parse(m['channel']);
    if (channel == null) throw FormatException('unknown channel: ${m['channel']}');
    final sequence = _reqInt(m, 'sequence');
    if (sequence <= 0) throw const FormatException('"sequence" must be greater than 0');
    final generated = parseWireTime(m['generated_at'], 'generated_at');
    final expires = parseWireTime(m['expires_at'], 'expires_at');
    if (!expires.isAfter(generated)) throw const FormatException('expires_at must be after generated_at');
    final rawComponents = m['components'];
    if (rawComponents != null && rawComponents is! List) throw const FormatException('"components" must be a list');
    return UpdateManifest(
      schemaVersion: _reqInt(m, 'schema_version'),
      channel: channel,
      sequence: sequence,
      generatedAt: generated,
      expiresAt: expires,
      repository: _optStr(m, 'repository', ''),
      components: [
        for (final c in (rawComponents as List<dynamic>? ?? const <dynamic>[])) ComponentRelease.fromJson(c),
      ],
    );
  }

  /// Releases of [componentId], newest version first.
  List<ComponentRelease> releasesFor(String componentId) {
    final list = [for (final c in components) if (c.id == componentId) c];
    list.sort((a, b) => b.parsedVersion.compareTo(a.parsedVersion));
    return list;
  }
}
