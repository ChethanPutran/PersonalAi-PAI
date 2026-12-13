import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:http/http.dart' as http;
import 'package:path_provider/path_provider.dart';

import '../../../core/api/api_client.dart';
import '../wake_word.dart';

/// Where the openWakeWord model files come from and how they are checked. The pretrained models are downloaded once from the
/// library's GitHub release and verified against these SHA-256 values; a file that does not match is deleted, never loaded.
/// (Hashes taken from the v0.5.1 release files.) Custom words come from this PAI server and are not pinned.
class WakeModelCatalog {
  static const releaseBase = 'https://github.com/dscripka/openWakeWord/releases/download/v0.5.1';

  static const melspectrogram = WakeModelFile(
    'melspectrogram.onnx',
    'ba2b0e0f8b7b875369a2c89cb13360ff53bac436f2895cced9f479fa65eb176f',
  );
  static const embedding = WakeModelFile(
    'embedding_model.onnx',
    '70d164290c1d095d1d4ee149bc5e00543250a7316b59f31d056cff7bd3075c1f',
  );

  static const words = <String, WakeModelFile>{
    'alexa': WakeModelFile('alexa_v0.1.onnx', '6ff566a01d12670e8d9e3c59da32651db1575d17272a601b7f8a39283dfbae3e'),
    'hey_jarvis': WakeModelFile(
      'hey_jarvis_v0.1.onnx',
      '94a13cfe60075b132f6a472e7e462e8123ee70861bc3fb58434a73712ee0d2cb',
    ),
    'hey_mycroft': WakeModelFile(
      'hey_mycroft_v0.1.onnx',
      'c2a311e8fa1338de89c31b3b46dc4dffd4af2f9a8d6ddead48893c2d301b1f18',
    ),
    'hey_rhasspy': WakeModelFile(
      'hey_rhasspy_v0.1.onnx',
      '5a9b3ed3be2910e35780e097905aa9f35a9c10038df47914cf2b3ec4d670f6ea',
    ),
    'timer': WakeModelFile('timer_v0.1.onnx', '371e44535470a29248b3b8f1bbbbaf2525c86417fd8f75c67fcf02ae0b9626df'),
    'weather': WakeModelFile('weather_v0.1.onnx', '8441da8e746899e8d969528d5bad5651cdd563079c05962788f77753041f60e7'),
  };
}

class WakeModelFile {
  final String name;
  final String sha256Hex;
  const WakeModelFile(this.name, this.sha256Hex);
  String get url => '${WakeModelCatalog.releaseBase}/$name';
}

class WakeModelPaths {
  final String melspectrogram;
  final String embedding;
  final String word;
  const WakeModelPaths(this.melspectrogram, this.embedding, this.word);
}

class WakeModelException implements Exception {
  final String message;
  WakeModelException(this.message);
  @override
  String toString() => message;
}

/// Downloads (once), verifies and caches the models in the app's support folder.
class WakeModelStore {
  final ApiClient api;
  final http.Client _http;
  final Future<Directory> Function() _dir;
  WakeModelStore(this.api, {http.Client? client, Future<Directory> Function()? directory})
    : _http = client ?? http.Client(),
      _dir = directory ?? (() async => Directory('${(await getApplicationSupportDirectory()).path}/wake_models'));

  Future<WakeModelPaths> ensure(WakeWordInfo word) async {
    final dir = await _dir();
    await dir.create(recursive: true);
    final mel = await _pinned(dir, WakeModelCatalog.melspectrogram);
    final emb = await _pinned(dir, WakeModelCatalog.embedding);
    final String wordPath;
    if (word.custom) {
      wordPath = await _custom(dir, word);
    } else {
      final f = WakeModelCatalog.words[word.id];
      if (f == null) throw WakeModelException('No pretrained model for "${word.label}".');
      wordPath = await _pinned(dir, f);
    }
    return WakeModelPaths(mel, emb, wordPath);
  }

  Future<String> _pinned(Directory dir, WakeModelFile f) async {
    final file = File('${dir.path}/${f.name}');
    if (await file.exists() && _hex(await file.readAsBytes()) == f.sha256Hex) return file.path;
    final r = await _http.get(Uri.parse(f.url)).timeout(const Duration(seconds: 60));
    if (r.statusCode != 200) throw WakeModelException('Could not download ${f.name} (HTTP ${r.statusCode}).');
    if (_hex(r.bodyBytes) != f.sha256Hex) {
      throw WakeModelException('The downloaded ${f.name} did not match its checksum; it was not used.');
    }
    await file.writeAsBytes(r.bodyBytes, flush: true);
    return file.path;
  }

  /// A custom model comes from the user's own PAI server. Re-fetched each start so a retrained model replaces the old one.
  Future<String> _custom(Directory dir, WakeWordInfo word) async {
    final file = File('${dir.path}/custom_${word.id}.onnx');
    try {
      final r = await api.send(http.Request('GET', api.urlFor('/voice/wake-words/${word.id}/model?format=onnx')));
      if (r.statusCode == 200 && r.bodyBytes.isNotEmpty) {
        await file.writeAsBytes(r.bodyBytes, flush: true);
      }
    } catch (_) {
      // offline: fall back to the copy already on the device
    }
    if (!await file.exists()) throw WakeModelException('The "${word.label}" model is not on this device yet.');
    return file.path;
  }

  static String _hex(Uint8List bytes) => sha256.convert(bytes).toString();
}
