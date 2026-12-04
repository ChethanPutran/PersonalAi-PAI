/// PEP 440 versions, release channels and version specifiers.
///
/// Port of `device/src/pai_update/versioning.py` (plus the parts of `packaging` it relies on). Pure Dart.
///
/// Ordering is PEP 440: `1.0.dev1 < 1.0a1 < 1.0b1 < 1.0rc1 < 1.0 < 1.0.post1`. The release channel is derived from
/// the version string itself, so a build cannot claim to be more stable than it is.
library;

enum ReleaseChannel {
  stable('stable', 0),
  beta('beta', 1),
  dev('dev', 2);

  const ReleaseChannel(this.wire, this.rank);

  /// The string used in manifests and URLs.
  final String wire;

  /// stable < beta < dev.
  final int rank;

  static ReleaseChannel? parse(Object? value) {
    if (value is! String) return null;
    for (final c in ReleaseChannel.values) {
      if (c.wire == value) return c;
    }
    return null;
  }
}

// PEP 440 (appendix B), case-insensitive, with the separators `-`, `_`, `.` that tags use.
// Groups: 1 epoch, 2 release, 3 pre (whole), 4 pre letter, 5 pre number, 6 post (whole), 7 implicit post number
// (`1.0-1`), 8 post letter, 9 post number, 10 dev (whole), 11 dev letter, 12 dev number, 13 local.
final RegExp _pep440 = RegExp(
  r'^(?:(\d+)!)?(\d+(?:\.\d+)*)'
  r'([-_.]?(alpha|beta|preview|pre|rc|a|b|c)[-_.]?(\d+)?)?'
  r'((?:-(\d+))|(?:[-_.]?(post|rev|r)[-_.]?(\d+)?))?'
  r'([-_.]?(dev)[-_.]?(\d+)?)?'
  r'(?:\+([a-z0-9]+(?:[-_.][a-z0-9]+)*))?$',
  caseSensitive: false,
);

class PepVersion implements Comparable<PepVersion> {
  PepVersion._({
    required this.epoch,
    required this.release,
    required this.preRank,
    required this.preNumber,
    required this.post,
    required this.dev,
    required this.local,
    required this.text,
  });

  final int epoch;

  /// Release segments, e.g. `[1, 3, 0]`.
  final List<int> release;

  /// 0 = alpha, 1 = beta, 2 = rc; null = not a pre-release.
  final int? preRank;
  final int? preNumber;
  final int? post;
  final int? dev;

  /// Local version segments (ints and lower-case strings), or null.
  final List<Object>? local;

  /// The normalised input (trimmed, leading `v` removed).
  final String text;

  bool get isDevRelease => dev != null;
  bool get isPreRelease => preRank != null || dev != null;
  bool get isPostRelease => post != null;
  bool get isAlpha => preRank == 0;

  /// The same version without its local part (`packaging`'s `public`).
  PepVersion get public => local == null
      ? this
      : PepVersion._(
          epoch: epoch,
          release: release,
          preRank: preRank,
          preNumber: preNumber,
          post: post,
          dev: dev,
          local: null,
          text: text,
        );

  List<int> get _trimmedRelease {
    final r = List<int>.of(release);
    while (r.length > 1 && r.last == 0) {
      r.removeLast();
    }
    return r;
  }

  /// Same epoch and release segments (ignoring trailing zeros)? Used by `<`, `>` specifier rules.
  bool sameBase(PepVersion other) =>
      epoch == other.epoch && _cmpInts(_trimmedRelease, other._trimmedRelease) == 0;

  @override
  int compareTo(PepVersion other) {
    var c = epoch.compareTo(other.epoch);
    if (c != 0) return c;
    c = _cmpInts(_trimmedRelease, other._trimmedRelease);
    if (c != 0) return c;
    c = _cmpInts(_preKey(), other._preKey());
    if (c != 0) return c;
    c = _cmpInts(_postKey(), other._postKey());
    if (c != 0) return c;
    c = _cmpInts(_devKey(), other._devKey());
    if (c != 0) return c;
    return _cmpLocal(local, other.local);
  }

  // `packaging._cmpkey`: a dev release of X sorts before X's alphas; no pre-release sorts after every pre-release.
  List<int> _preKey() {
    if (preRank == null && post == null && dev != null) return const [-1, 0, 0];
    if (preRank == null) return const [1, 0, 0];
    return [0, preRank!, preNumber ?? 0];
  }

  List<int> _postKey() => post == null ? const [-1, 0] : [0, post!];

  List<int> _devKey() => dev == null ? const [1, 0] : [0, dev!];

  @override
  bool operator ==(Object other) => other is PepVersion && compareTo(other) == 0;

  @override
  int get hashCode =>
      Object.hash(epoch, Object.hashAll(_trimmedRelease), Object.hashAll(_preKey()), Object.hashAll(_postKey()),
          Object.hashAll(_devKey()));

  bool operator >(PepVersion other) => compareTo(other) > 0;
  bool operator <(PepVersion other) => compareTo(other) < 0;
  bool operator >=(PepVersion other) => compareTo(other) >= 0;
  bool operator <=(PepVersion other) => compareTo(other) <= 0;

  @override
  String toString() => text;
}

int _cmpInts(List<int> a, List<int> b) {
  final n = a.length > b.length ? a.length : b.length;
  for (var i = 0; i < n; i++) {
    final x = i < a.length ? a[i] : 0;
    final y = i < b.length ? b[i] : 0;
    if (x != y) return x < y ? -1 : 1;
  }
  return 0;
}

// Python compares the lengths of the key lists only through zero padding for release; for the other keys the lists
// have equal length, so `_cmpInts` is exact there too.

int _cmpLocal(List<Object>? a, List<Object>? b) {
  if (a == null && b == null) return 0;
  if (a == null) return -1;
  if (b == null) return 1;
  final n = a.length < b.length ? a.length : b.length;
  for (var i = 0; i < n; i++) {
    final x = a[i], y = b[i];
    if (x is int && y is int) {
      if (x != y) return x < y ? -1 : 1;
    } else if (x is int) {
      return 1; // numeric segments sort after alphanumeric ones
    } else if (y is int) {
      return -1;
    } else {
      final c = (x as String).compareTo(y as String);
      if (c != 0) return c < 0 ? -1 : 1;
    }
  }
  if (a.length == b.length) return 0;
  return a.length < b.length ? -1 : 1;
}

/// Parses [value] like Python's `parse_version`: trims, drops leading `v`/`V`, then PEP 440. Null when invalid.
PepVersion? parseVersion(String? value) {
  if (value == null) return null;
  var s = value.trim();
  if (s.isEmpty) return null;
  while (s.startsWith('v') || s.startsWith('V')) {
    s = s.substring(1);
  }
  final m = _pep440.firstMatch(s);
  if (m == null) return null;

  final release = <int>[];
  for (final part in m.group(2)!.split('.')) {
    final n = int.tryParse(part);
    if (n == null) return null;
    release.add(n);
  }
  final epoch = m.group(1) == null ? 0 : int.tryParse(m.group(1)!);
  if (epoch == null) return null;

  int? preRank;
  int? preNumber;
  final preLetter = m.group(4)?.toLowerCase();
  if (preLetter != null) {
    switch (preLetter) {
      case 'a':
      case 'alpha':
        preRank = 0;
      case 'b':
      case 'beta':
        preRank = 1;
      default: // c, rc, pre, preview
        preRank = 2;
    }
    preNumber = m.group(5) == null ? 0 : int.tryParse(m.group(5)!);
    if (preNumber == null) return null;
  }

  int? post;
  if (m.group(6) != null) {
    final digits = m.group(7) ?? m.group(9);
    post = digits == null ? 0 : int.tryParse(digits);
    if (post == null) return null;
  }

  int? dev;
  if (m.group(10) != null) {
    dev = m.group(12) == null ? 0 : int.tryParse(m.group(12)!);
    if (dev == null) return null;
  }

  List<Object>? local;
  final localText = m.group(13);
  if (localText != null) {
    local = [
      for (final seg in localText.toLowerCase().split(RegExp(r'[-_.]'))) int.tryParse(seg) ?? seg,
    ];
  }

  return PepVersion._(
    epoch: epoch,
    release: release,
    preRank: preRank,
    preNumber: preNumber,
    post: post,
    dev: dev,
    local: local,
    text: s,
  );
}

/// Like [parseVersion] but throws [FormatException] for an invalid version.
PepVersion requireVersion(String value) {
  final v = parseVersion(value);
  if (v == null) throw FormatException('not a valid version: "$value"');
  return v;
}

/// dev if `.dev` or alpha; beta if `b` / `rc`; otherwise stable. Throws [FormatException] on an invalid version.
ReleaseChannel releaseChannel(String version) {
  final v = requireVersion(version);
  if (v.isDevRelease) return ReleaseChannel.dev;
  if (v.preRank != null) return v.isAlpha ? ReleaseChannel.dev : ReleaseChannel.beta;
  return ReleaseChannel.stable;
}

/// May a client following [client] install a release of channel [release]?
bool channelAllows(ReleaseChannel client, ReleaseChannel release) => release.rank <= client.rank;

/// -1, 0 or 1 by PEP 440 ordering. Throws [FormatException] if either version is invalid.
int compareVersions(String a, String b) => requireVersion(a).compareTo(requireVersion(b)).sign;

/// True only when both parse and [candidate] is strictly greater.
bool isNewer(String? candidate, String? current) {
  final c = parseVersion(candidate), cur = parseVersion(current);
  return c != null && cur != null && c > cur;
}

// ---------------------------------------------------------------------------------------------------------------
// Version specifiers (the `requires` map of a release): ">=1.0.0,<2", "==1.2.*", "~=1.4", "!=1.3.1".

class _Clause {
  _Clause(this.op, this.version, this.wildcard);
  final String op;
  final PepVersion version;
  final bool wildcard;
}

final RegExp _clauseRe = RegExp(r'^(~=|==|!=|<=|>=|<|>)\s*([^\s]+)$');

class VersionSpecifierSet {
  VersionSpecifierSet._(this._clauses);

  final List<_Clause> _clauses;

  /// Null when [spec] is not a valid specifier set. (`===` arbitrary equality is not supported and counts as invalid.)
  static VersionSpecifierSet? tryParse(String spec) {
    final clauses = <_Clause>[];
    for (final raw in spec.split(',')) {
      final item = raw.trim();
      if (item.isEmpty) {
        if (spec.trim().isEmpty) continue; // "" is the empty (match-all) set
        return null;
      }
      final m = _clauseRe.firstMatch(item);
      if (m == null) return null;
      final op = m.group(1)!;
      var vText = m.group(2)!;
      var wildcard = false;
      if (vText.endsWith('.*')) {
        if (op != '==' && op != '!=') return null;
        wildcard = true;
        vText = vText.substring(0, vText.length - 2);
      }
      final v = parseVersion(vText);
      if (v == null) return null;
      if (wildcard && (v.preRank != null || v.post != null || v.dev != null || v.local != null)) return null;
      if (op == '~=' && v.release.length < 2) return null;
      if (v.local != null && op != '==' && op != '!=') return null;
      clauses.add(_Clause(op, v, wildcard));
    }
    return VersionSpecifierSet._(clauses);
  }

  /// All clauses must hold. Pre-releases are accepted (the updater always asks with `prereleases=True`).
  bool contains(PepVersion v) => _clauses.every((c) => _holds(c, v));

  static bool _prefixMatch(PepVersion v, PepVersion spec) {
    if (v.epoch != spec.epoch) return false;
    for (var i = 0; i < spec.release.length; i++) {
      final x = i < v.release.length ? v.release[i] : 0;
      if (x != spec.release[i]) return false;
    }
    return true;
  }

  static bool _holds(_Clause c, PepVersion v) {
    final s = c.version;
    switch (c.op) {
      case '==':
        if (c.wildcard) return _prefixMatch(v, s);
        return (s.local == null ? v.public : v).compareTo(s) == 0;
      case '!=':
        if (c.wildcard) return !_prefixMatch(v, s);
        return (s.local == null ? v.public : v).compareTo(s) != 0;
      case '>=':
        return v.public >= s;
      case '<=':
        return v.public <= s;
      case '>':
        if (!(v.public > s)) return false;
        if (!s.isPostRelease && v.isPostRelease && v.sameBase(s)) return false;
        if (v.local != null && v.sameBase(s)) return false;
        return true;
      case '<':
        if (!(v.public < s)) return false;
        if (!s.isPreRelease && v.isPreRelease && v.sameBase(s)) return false;
        return true;
      case '~=':
        if (!(v.public >= s)) return false;
        final prefix = s.release.sublist(0, s.release.length - 1);
        if (v.epoch != s.epoch) return false;
        for (var i = 0; i < prefix.length; i++) {
          final x = i < v.release.length ? v.release[i] : 0;
          if (x != prefix[i]) return false;
        }
        return true;
    }
    return false;
  }
}
