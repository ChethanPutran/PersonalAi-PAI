/// Where artifacts and manifests are fetched from, and how the bytes are checked.
///
/// Port of `device/src/pai_update/source.py` + `verify.py`. Transport is NOT trusted: everything fetched is verified
/// afterwards (signature on manifests, exact size + sha256 on artifacts), so a mirror or CDN cannot install anything.
/// Still defended here: https only, a host allow-list that is re-checked on EVERY redirect (redirects are followed
/// by hand), resumable downloads (`Range` into a `.part` file), a hard cap at the SIGNED size (Content-Length is never
/// trusted), retry with backoff.
///
/// No Flutter imports. The downloader never sends the PAI backend token: it uses a plain Dio with no auth.
library;

import 'dart:async';
import 'dart:io';
import 'dart:math';
import 'dart:typed_data';

import 'package:crypto/crypto.dart' as crypto;
import 'package:dio/dio.dart';

import 'update_errors.dart';

/// Hosts artifacts and fallback manifests may come from (same list as `DEFAULT_ALLOWED_HOSTS` in Python).
const List<String> kAllowedUpdateHosts = [
  'github.com',
  'objects.githubusercontent.com',
  'release-assets.githubusercontent.com',
  'github-releases.githubusercontent.com',
];

const int kMaxRedirects = 5;
const int kMaxManifestBytes = 4 * 1024 * 1024;

/// Throws [UpdateException] (`download_failed`) unless [url] is https, has a host, no credentials, and the host is
/// in [allowedHosts].
void checkUpdateUrl(String url, [Iterable<String> allowedHosts = kAllowedUpdateHosts]) {
  final u = Uri.tryParse(url);
  if (u == null || u.scheme != 'https' || u.host.isEmpty) {
    throw UpdateException(UpdateException.downloadFailed, 'refusing non-https url: $url');
  }
  if (u.userInfo.isNotEmpty) {
    throw UpdateException(UpdateException.downloadFailed, 'refusing url with credentials: ${u.host}');
  }
  final allowed = {for (final h in allowedHosts) h.toLowerCase()};
  if (!allowed.contains(u.host.toLowerCase())) {
    throw UpdateException(UpdateException.downloadFailed, 'host ${u.host} is not in the allowed update hosts');
  }
}

/// The absolute URL a `Location` header points to, relative to the URL that answered.
String resolveRedirect(String current, String location) => Uri.parse(current).resolve(location).toString();

bool isRedirectStatus(int status) => status == 301 || status == 302 || status == 303 || status == 307 || status == 308;

// ---- integrity ------------------------------------------------------------------------------------------------

class _DigestSink implements Sink<crypto.Digest> {
  crypto.Digest? value;

  @override
  void add(crypto.Digest data) => value = data;

  @override
  void close() {}
}

/// Lower-case hex sha256 of a file, read in chunks (never loads the whole file).
Future<String> sha256OfFile(File file) async {
  final sink = _DigestSink();
  final input = crypto.sha256.startChunkedConversion(sink);
  await for (final chunk in file.openRead()) {
    input.add(chunk);
  }
  input.close();
  return sink.value.toString();
}

/// Throws `integrity_failed` unless [file] has exactly the signed [size] and [sha256]. Does not delete anything.
Future<void> verifyFileIntegrity(File file, {required String sha256, required int size}) async {
  final actual = await file.length();
  if (actual != size) {
    throw UpdateException(UpdateException.integrityFailed, 'size $actual != signed size $size');
  }
  final digest = await sha256OfFile(file);
  if (digest != sha256.toLowerCase()) {
    throw const UpdateException(UpdateException.integrityFailed, 'sha256 does not match the signed manifest');
  }
}

// ---- transport ------------------------------------------------------------------------------------------------

typedef DownloadProgress = void Function(int received, int total);

class _Retryable implements Exception {
  _Retryable(this.message, [this.retryAfter]);
  final String message;
  final double? retryAfter;
  @override
  String toString() => message;
}

class UpdateHttp {
  UpdateHttp({
    Dio? dio,
    Iterable<String> allowedHosts = kAllowedUpdateHosts,
    this.attempts = 4,
    Future<void> Function(Duration)? sleep,
    this.userAgent = 'pai-updater/1',
  }) : _dio =
           dio ??
           Dio(BaseOptions(connectTimeout: const Duration(seconds: 30), receiveTimeout: const Duration(seconds: 60))),
       allowedHosts = List<String>.unmodifiable(allowedHosts),
       _sleep = sleep ?? Future<void>.delayed;

  final Dio _dio;
  final List<String> allowedHosts;
  final int attempts;
  final String userAgent;
  final Future<void> Function(Duration) _sleep;
  final Random _rng = Random();

  /// GET with manual, re-validated redirects. The caller must consume or drop the body.
  Future<Response<ResponseBody>> _get(String url, Map<String, String> headers, CancelToken? cancel) async {
    var current = url;
    for (var i = 0; i <= kMaxRedirects; i++) {
      checkUpdateUrl(current, allowedHosts);
      final resp = await _dio.get<ResponseBody>(
        current,
        options: Options(
          responseType: ResponseType.stream,
          followRedirects: false,
          validateStatus: (_) => true,
          headers: {'User-Agent': userAgent, 'Accept-Encoding': 'identity', ...headers},
        ),
        cancelToken: cancel,
      );
      final status = resp.statusCode ?? 0;
      final location = resp.headers.value('location');
      if (isRedirectStatus(status) && location != null && location.isNotEmpty) {
        await _drain(resp);
        current = resolveRedirect(current, location);
        continue;
      }
      return resp;
    }
    throw const UpdateException(UpdateException.downloadFailed, 'too many redirects');
  }

  Future<void> _drain(Response<ResponseBody> resp) async {
    try {
      await resp.data?.stream.drain<void>();
    } catch (_) {
      /* a redirect body we do not need */
    }
  }

  static double? _retryAfter(Response<ResponseBody> resp) {
    final v = resp.headers.value('retry-after');
    return v == null ? null : double.tryParse(v);
  }

  static bool _transientStatus(int s) => s == 429 || s == 500 || s == 502 || s == 503 || s == 504;

  Future<T> _withRetries<T>(Future<T> Function() op) async {
    Object? last;
    for (var i = 0; i < attempts; i++) {
      try {
        return await op();
      } on _Retryable catch (e) {
        last = e;
        if (i + 1 < attempts) await _backoff(i, e.retryAfter);
      } on DioException catch (e) {
        if (e.type == DioExceptionType.cancel) {
          throw const UpdateException(UpdateException.downloadFailed, 'download cancelled');
        }
        final inner = e.error;
        if (inner is UpdateException) throw inner;
        final fatal = e.type == DioExceptionType.badCertificate || inner is HandshakeException || inner is TlsException;
        if (fatal) {
          throw UpdateException(
            UpdateException.downloadFailed,
            'secure connection failed: ${e.message ?? e.type.name}',
          );
        }
        last = e;
        if (i + 1 < attempts) await _backoff(i, null);
      } on SocketException catch (e) {
        last = e;
        if (i + 1 < attempts) await _backoff(i, null);
      } on TimeoutException catch (e) {
        last = e;
        if (i + 1 < attempts) await _backoff(i, null);
      } on HttpException catch (e) {
        last = e;
        if (i + 1 < attempts) await _backoff(i, null);
      }
    }
    throw UpdateException(UpdateException.downloadFailed, 'download failed after $attempts attempts: $last');
  }

  Future<void> _backoff(int attempt, double? retryAfter) {
    final base = min(30.0, pow(2, attempt).toDouble()) * (0.5 + _rng.nextDouble());
    final seconds = retryAfter == null ? base : max(base, min(retryAfter, 120.0));
    return _sleep(Duration(milliseconds: (seconds * 1000).round()));
  }

  /// Fetches a small file (a manifest). Returns null on 404; throws on any other failure. Never reads more than
  /// [maxBytes].
  Future<Uint8List?> fetchBytes(String url, {int maxBytes = kMaxManifestBytes, CancelToken? cancel}) async {
    checkUpdateUrl(url, allowedHosts);
    return _withRetries<Uint8List?>(() async {
      final resp = await _get(url, const {}, cancel);
      final status = resp.statusCode ?? 0;
      if (status == 404) {
        await _drain(resp);
        return null;
      }
      if (_transientStatus(status)) {
        final ra = _retryAfter(resp);
        await _drain(resp);
        throw _Retryable('HTTP $status', ra);
      }
      if (status != 200) {
        await _drain(resp);
        throw UpdateException(UpdateException.downloadFailed, 'HTTP $status for $url');
      }
      final buf = BytesBuilder(copy: false);
      var total = 0;
      await for (final chunk in resp.data!.stream) {
        total += chunk.length;
        if (total > maxBytes) {
          throw const UpdateException(UpdateException.badManifest, 'manifest is too large');
        }
        buf.add(chunk);
      }
      return buf.takeBytes();
    });
  }

  /// Downloads [url] to [dest] (final path), resuming a previous `<dest>.part`. Never writes more than [size] bytes.
  /// The result is verified (exact size and [sha256]) BEFORE it is renamed to [dest]; on a mismatch the partial file
  /// is deleted and `integrity_failed` is thrown.
  Future<File> downloadFile({
    required String url,
    required File dest,
    required int size,
    required String sha256,
    DownloadProgress? onProgress,
    CancelToken? cancel,
  }) async {
    checkUpdateUrl(url, allowedHosts); // fail before touching the disk
    await dest.parent.create(recursive: true);
    final part = File('${dest.path}.part');

    Future<void> once() async {
      var have = await part.exists() ? await part.length() : 0;
      if (have > size) {
        await part.delete();
        have = 0;
      }
      final headers = <String, String>{if (have > 0) 'Range': 'bytes=$have-'};
      final resp = await _get(url, headers, cancel);
      final status = resp.statusCode ?? 0;
      if (_transientStatus(status)) {
        final ra = _retryAfter(resp);
        await _drain(resp);
        throw _Retryable('HTTP $status', ra);
      }
      if (status == 416 && have == size) {
        await _drain(resp);
        return;
      }
      if (status == 200) {
        have = 0; // the server ignored Range: start over
      } else if (status == 206) {
        final cr = resp.headers.value('content-range');
        final m = cr == null ? null : RegExp(r'^bytes\s+(\d+)-').firstMatch(cr);
        if (m != null && int.tryParse(m.group(1)!) != have) {
          await _drain(resp);
          if (await part.exists()) await part.delete();
          throw _Retryable('server resumed at the wrong offset');
        }
      } else {
        await _drain(resp);
        throw UpdateException(UpdateException.downloadFailed, 'HTTP $status for $url');
      }
      final raf = await part.open(mode: have > 0 ? FileMode.append : FileMode.write);
      try {
        await for (final chunk in resp.data!.stream) {
          have += chunk.length;
          if (have > size) {
            // never trust Content-Length: the SIGNED size is the cap
            throw const UpdateException(UpdateException.downloadFailed, 'download is larger than the signed size');
          }
          await raf.writeFrom(chunk);
          onProgress?.call(have, size);
        }
        await raf.flush();
      } finally {
        await raf.close();
      }
    }

    try {
      await _withRetries<void>(once);
    } on UpdateException catch (e) {
      // An oversized body can never become valid: do not keep the junk around for a resume.
      if (e.message.contains('larger than the signed size') && await part.exists()) {
        await part.delete();
      }
      rethrow;
    }

    final got = await part.exists() ? await part.length() : 0;
    if (got != size) {
      throw UpdateException(UpdateException.downloadFailed, 'incomplete download ($got of $size bytes)');
    }
    try {
      await verifyFileIntegrity(part, sha256: sha256, size: size);
    } on UpdateException {
      if (await part.exists()) await part.delete();
      rethrow;
    }
    if (await dest.exists()) await dest.delete();
    await part.rename(dest.path);
    return dest;
  }
}
