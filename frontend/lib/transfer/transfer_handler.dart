// lib/transfer/transfer_handler.dart
//
// Sending and receiving one file on this phone / desktop (the Flutter twin of `pai_device.transfer.handler`).
// The backend sends `transfer.upload` (send one of MY files) or `transfer.download` (receive one). This device
// applies its OWN rules ([TransferPolicy]), a size cap and a checksum on both ends, and never overwrites an
// existing file. Every refusal is reported to the backend in plain words; nothing half-written is left behind.
import 'dart:async';
import 'dart:convert' show ByteConversionSink;
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import 'package:path/path.dart' as p;

import '../core/api/api_client.dart';
import 'transfer_api.dart';
import 'transfer_policy.dart';

const int kTransferMaxBytes = 1024 * 1024 * 1024;
const int _chunk = 4 * 1024 * 1024;
const int _retries = 5;

class _Refused implements Exception {
  _Refused(this.message);
  final String message;
  @override
  String toString() => message;
}

class _DigestSink implements Sink<Digest> {
  Digest? value;
  @override
  void add(Digest data) => value = data;
  @override
  void close() {}
}

/// A running SHA-256 you can feed block by block.
class _Hash {
  _Hash() {
    _conv = sha256.startChunkedConversion(_sink);
  }
  final _sink = _DigestSink();
  late final ByteConversionSink _conv;
  void add(List<int> b) => _conv.add(b);
  String hex() {
    _conv.close();
    return _sink.value.toString();
  }
}

Future<String> sha256OfFile(String path) async {
  final h = _Hash();
  await for (final block in File(path).openRead()) {
    h.add(block);
  }
  return h.hex();
}

String cleanName(String name) {
  var base = p.posix.basename(name.replaceAll('\\', '/')).trim();
  base = base.runes
      .where((r) => r >= 0x20 && r != 0x7f && !'<>:"|?*'.contains(String.fromCharCode(r)))
      .map(String.fromCharCode)
      .join();
  if (base.length > 200) base = base.substring(0, 200);
  base = base.replaceAll(RegExp(r'^[. ]+|[. ]+$'), '');
  return base.isEmpty ? 'file' : base;
}

/// `name`, then `name (1).ext`, `name (2).ext` ... : the first path in [dir] that does not exist.
String uniqueTarget(String dir, String name) {
  final ext = p.extension(name);
  final stem = ext.isEmpty ? name : name.substring(0, name.length - ext.length);
  var candidate = p.join(dir, name);
  var n = 0;
  while (FileSystemEntity.typeSync(candidate, followLinks: false) != FileSystemEntityType.notFound) {
    n++;
    candidate = p.join(dir, '$stem ($n)$ext');
  }
  return candidate;
}

class TransferHandler {
  TransferHandler({
    required this.api,
    required this.policy,
    required this.defaultDir,
    this.home,
    this.maxBytes = kTransferMaxBytes,
    this.isAndroid = false,
    this.concurrency = 2,
    Future<void> Function(Duration)? sleep,
  }) : _sleep = sleep ?? Future<void>.delayed;

  final TransferApi api;
  final TransferPolicy policy;

  /// Where a received file goes when the sender named no destination.
  final Future<String> Function() defaultDir;
  final String? home;
  final int maxBytes;
  final bool isAndroid;
  final int concurrency;
  final Future<void> Function(Duration) _sleep;
  int _running = 0;
  final _waiting = <Completer<void>>[];

  /// The owner paused these (`transfer.pause`): the running send or receive stops at its next chunk, keeping what
  /// arrived, and is not reported as a failure.
  final _paused = <String>{};

  /// One send or receive per transfer at a time (a resume that arrives before the old run noticed the pause).
  final _active = <String>{};

  /// Whether the server holds [tid] paused (a refused chunk or download may mean this device missed the frame).
  Future<bool> _pausedOnServer(String tid) async {
    try {
      return (await api.get(tid))['status'] == 'paused';
    } catch (_) {
      return false;
    }
  }

  void _checkPaused(String tid) {
    if (_paused.contains(tid)) throw _Paused();
  }

  Future<void> _acquire() async {
    if (_running < concurrency) {
      _running++;
      return;
    }
    final c = Completer<void>();
    _waiting.add(c);
    await c.future;
  }

  void _release() {
    if (_waiting.isNotEmpty) {
      _waiting.removeAt(0).complete();
    } else {
      _running--;
    }
  }

  /// A `transfer.upload` / `transfer.download` / `transfer.pause` frame. Never throws: a failure is reported to
  /// the backend. A new upload / download frame for a paused transfer is its resume.
  Future<void> handle(Map<String, dynamic> message) async {
    final type = message['type']?.toString();
    final tid = message['transfer_id']?.toString() ?? '';
    if (tid.isEmpty) return;
    if (type == 'transfer.pause') {
      _paused.add(tid);
      return;
    }
    if (type != 'transfer.upload' && type != 'transfer.download') return;
    _paused.remove(tid);
    if (!_active.add(tid)) return; // still running: it simply carries on
    await _acquire();
    try {
      if (type == 'transfer.upload') {
        await upload(tid, message['path']?.toString() ?? '', message['max_bytes']);
      } else {
        await download(tid, message);
      }
    } on _Paused {
      debugPrint('[Transfer] $tid paused; what arrived is kept');
    } on _Refused catch (e) {
      await api.fail(tid, e.message);
    } on FileSystemException catch (e) {
      await api.fail(tid, _plainFs(e));
    } catch (e, st) {
      if (e is ApiException && e.statusCode == 409 && await _pausedOnServer(tid)) {
        debugPrint('[Transfer] $tid paused; what arrived is kept');
      } else {
        debugPrint('[Transfer] $tid failed: $e\n$st');
        await api.fail(tid, '${e.runtimeType}: $e');
      }
    } finally {
      _active.remove(tid);
      _release();
    }
  }

  int _limit(Object? serverMax) =>
      serverMax is int && serverMax > 0 ? (serverMax < maxBytes ? serverMax : maxBytes) : maxBytes;

  String _plainFs(FileSystemException e) {
    final code = e.osError?.errorCode;
    if (code == 13 || code == 1) {
      return isAndroid
          ? 'Android did not let PAI use that file. Turn on "All files access" for PAI (Plugins > Files) or pick a folder PAI may use.'
          : 'permission denied on that file';
    }
    if (code == 28) return 'this device has no space left';
    if (code == 2) return 'the file does not exist on this device';
    return 'file error: ${e.osError?.message ?? e.message}';
  }

  // ------------------------------------------------------------------ sending
  Future<void> upload(String tid, String path, Object? serverMax) async {
    final refusal = await policy.refusal(path, write: false);
    if (refusal != null) throw _Refused('this device will not send that file: $refusal');
    final String real;
    try {
      real = File(path).resolveSymbolicLinksSync();
    } on FileSystemException {
      throw _Refused('the file does not exist on this device');
    }
    if (FileSystemEntity.typeSync(real) != FileSystemEntityType.file) {
      throw _Refused('that is not a regular file (folders cannot be sent; send one file at a time)');
    }
    // The resolved target must be allowed too: a link from an allowed folder to a secret is not followed.
    final again = await policy.refusal(real, write: false);
    if (again != null) throw _Refused('this device will not send that file: $again');
    final before = File(real).statSync();
    final limit = _limit(serverMax);
    if (before.size > limit) throw _Refused('the file is larger than the ${limit ~/ (1024 * 1024)} MB limit');

    final digest = await sha256OfFile(real);
    final info = await api.begin(tid, before.size, digest, p.basename(real));
    var pos = (info['received'] as num?)?.toInt() ?? 0;
    var failures = 0;
    var lastTenth = 0;
    final raf = await File(real).open();
    try {
      while (pos < before.size) {
        _checkPaused(tid);
        await raf.setPosition(pos);
        final block = await raf.read(before.size - pos < _chunk ? before.size - pos : _chunk);
        if (block.isEmpty) throw _Refused('the file got shorter while it was being sent');
        try {
          pos = await api.putChunk(tid, pos, block);
          failures = 0;
          final tenth = pos * 10 ~/ before.size;
          if (tenth > lastTenth) {
            lastTenth = tenth;
            debugPrint('[Transfer] $tid sending: ${tenth * 10}%');
          }
        } catch (e) {
          if (e is ApiException && e.statusCode == 409 && await _pausedOnServer(tid)) throw _Paused();
          if (!_transient(e, const {409, 500, 502, 503, 504})) rethrow;
          failures++;
          if (failures > _retries) rethrow;
          pos = await _resync(tid, pos, failures);
        }
      }
    } finally {
      await raf.close();
    }
    final after = File(real).statSync();
    if (after.size != before.size || after.modified != before.modified) {
      throw _Refused('the file changed while it was being sent; try again when it is not being written');
    }
    await api.finish(tid);
  }

  /// After a failed chunk: wait a little, ask the server where it got to, carry on from there.
  Future<int> _resync(String tid, int pos, int failures) async {
    await _sleep(Duration(seconds: (1 << failures).clamp(1, 20)));
    try {
      return ((await api.get(tid))['received'] as num?)?.toInt() ?? pos;
    } catch (_) {
      return pos;
    }
  }

  // ------------------------------------------------------------------ receiving
  Future<String> _destination(String? destPath, String filename) async {
    var name = cleanName(filename);
    String dir;
    if (destPath == null || destPath.isEmpty) {
      dir = await defaultDir();
    } else {
      var raw = destPath;
      if (raw.startsWith('~') && home != null) raw = '$home${raw.substring(1)}';
      if (raw.endsWith('/') || Directory(raw).existsSync()) {
        dir = raw;
      } else {
        dir = p.dirname(raw);
        name = cleanName(p.basename(raw));
      }
    }
    final target = p.join(dir, name);
    final refusal = await policy.refusal(target, write: true);
    if (refusal != null) throw _Refused('this device will not save a file there: $refusal');
    return target;
  }

  Future<void> download(String tid, Map<String, dynamic> m) async {
    final size = m['size'];
    final sha = m['sha256']?.toString() ?? '';
    if (size is! int || size < 0 || sha.length != 64) throw _Refused('the backend sent an invalid transfer');
    final limit = _limit(m['max_bytes']);
    if (size > limit) throw _Refused("the file is larger than this device's ${limit ~/ (1024 * 1024)} MB limit");
    final target = await _destination(m['dest_path']?.toString(), m['filename']?.toString() ?? 'file');
    final dir = p.dirname(target);
    await Directory(dir).create(recursive: true);
    final part = p.join(dir, '.pai-$tid.part');

    Future<_Hash> rehash() async {
      final h = _Hash();
      if (File(part).existsSync()) {
        await for (final b in File(part).openRead()) {
          h.add(b);
        }
      }
      return h;
    }

    var keepPart = false;
    try {
      var offset = File(part).existsSync() ? File(part).lengthSync() : 0;
      if (offset > size) {
        File(part).deleteSync();
        offset = 0;
      }
      var hash = await rehash(); // a partial copy from before: re-hash it, then continue
      var failures = 0;
      var lastTenth = 0;
      while (offset < size) {
        _checkPaused(tid);
        final sink = File(part).openWrite(mode: FileMode.append);
        try {
          await for (final block in api.download(tid, offset: offset)) {
            if (_paused.contains(tid)) break;
            sink.add(block);
            hash.add(block);
            offset += block.length;
            final tenth = size == 0 ? 10 : offset * 10 ~/ size;
            if (tenth > lastTenth) {
              lastTenth = tenth;
              debugPrint('[Transfer] $tid receiving: ${tenth * 10}%');
            }
          }
          failures = 0;
        } catch (e) {
          if (e is ApiException && e.statusCode == 409 && await _pausedOnServer(tid)) throw _Paused();
          if (!_transient(e, const {500, 502, 503, 504})) rethrow;
          failures++;
          if (failures > _retries) rethrow;
        } finally {
          await sink.flush();
          await sink.close();
        }
        if (offset < size && failures > 0) {
          await _sleep(Duration(seconds: (1 << failures).clamp(1, 20)));
          offset = File(part).lengthSync(); // keep what was written; the hash must match it
          hash = await rehash();
        } else if (offset < size && failures == 0) {
          // The server ends the stream when the owner pauses: keep the partial copy for Resume.
          if (_paused.contains(tid) || await _pausedOnServer(tid)) throw _Paused();
          break; // the stream ended early without an error
        }
      }
      if (offset != size || hash.hex() != sha) {
        throw _Refused('the received file does not match its checksum; it was discarded');
      }
      // Reserve a name no other file has (exclusive create), then move the finished copy over our own placeholder:
      // an existing file is never replaced.
      var finalPath = uniqueTarget(dir, p.basename(target));
      while (true) {
        try {
          await File(finalPath).create(exclusive: true);
          break;
        } on FileSystemException {
          finalPath = uniqueTarget(dir, p.basename(target));
        }
      }
      await File(part).rename(finalPath);
      await api.complete(tid, finalPath);
    } on _Paused {
      keepPart = true; // Resume continues from it with a Range request
      rethrow;
    } finally {
      if (!keepPart) {
        try {
          final f = File(part);
          if (f.existsSync()) f.deleteSync(); // the partial copy never outlives this call, unless paused
        } catch (_) {}
      }
    }
  }
}

/// A failure worth retrying: the network dropped, or the server said "try again" ([retryStatus]).
bool _transient(Object e, Set<int> retryStatus) =>
    e is SocketException ||
    e is http.ClientException ||
    e is TimeoutException ||
    (e is ApiException && retryStatus.contains(e.statusCode));

/// The owner paused the transfer: stop quietly, nothing is reported as a failure.
class _Paused implements Exception {}
