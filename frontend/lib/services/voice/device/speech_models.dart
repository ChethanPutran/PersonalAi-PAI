import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import 'package:path_provider/path_provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../../../core/api/api_client.dart';
import '../voice_events.dart' show SpeechPlace;
import '../voice_tuning.dart';
import 'device_listener.dart';
import 'device_speaker.dart';
import 'moonshine_ffi.dart';

/// One file of a speech model: where it is and what it must be.
class SpeechModelFile {
  final String name;
  final String url;
  final int size;
  final String sha256Hex;
  const SpeechModelFile({required this.name, required this.url, required this.size, required this.sha256Hex});

  static const _host = 'download.moonshine.ai';
  static final _segment = RegExp(r'^[A-Za-z0-9_-][A-Za-z0-9._-]*$');

  /// Throws [FormatException] for a name that would leave the models folder or a download from anywhere else.
  factory SpeechModelFile.fromJson(Map<String, dynamic> j) {
    final file = SpeechModelFile(
      name: j['name'] as String,
      url: j['url'] as String,
      size: (j['size'] as num).toInt(),
      sha256Hex: j['sha256'] as String,
    );
    final uri = Uri.parse(file.url);
    if (!file.name.split('/').every(_segment.hasMatch) || uri.scheme != 'https' || uri.host != _host) {
      throw FormatException('unexpected speech model file ${file.name}');
    }
    return file;
  }

  Map<String, Object?> toJson() => {'name': name, 'url': url, 'size': size, 'sha256': sha256Hex};
}

/// What a speech model does. [list] is its list in the server's answer, [key] names the saved choice.
enum SpeechKind {
  listening('listen'),
  speaking('speak');

  const SpeechKind(this.key);
  final String key;
  String get list => name;
}

/// A speech-to-text model for one language, or a voice, that this device can run.
class SpeechModel {
  final String id;
  final String label;
  final String language;
  final int arch; // speech-to-text only
  final List<SpeechModelFile> files;
  const SpeechModel({
    required this.id,
    required this.label,
    required this.language,
    required this.arch,
    required this.files,
  });

  factory SpeechModel.fromJson(Map<String, dynamic> j) => SpeechModel(
    id: j['id'] as String,
    label: j['label'] as String,
    language: j['language'] as String,
    arch: (j['arch'] as num?)?.toInt() ?? 0,
    files: [for (final f in j['files'] as List) SpeechModelFile.fromJson(f as Map<String, dynamic>)],
  );

  Map<String, Object?> toJson() => {
    'id': id,
    'label': label,
    'language': language,
    'arch': arch,
    'files': [for (final f in files) f.toJson()],
  };

  int get bytes => files.fold(0, (sum, f) => sum + f.size);
}

/// This device's choice: where speech is recognized (or spoken), and the model or voice used when that is here. The server is the default.
class SpeechChoice {
  final SpeechPlace place;
  final SpeechModel? model;
  const SpeechChoice({this.place = SpeechPlace.server, this.model});
}

/// Remembers the choice on this device. The whole model entry is kept, so starting a call needs no question to the server.
class SpeechChoiceStore {
  static String _kPlace(SpeechKind kind) => 'voice.${kind.key}_place';
  static String _kModel(SpeechKind kind) => 'voice.${kind.key}_model';

  static Future<SpeechChoice> load(SpeechKind kind) async {
    try {
      final p = await SharedPreferences.getInstance();
      final model = p.getString(_kModel(kind));
      return SpeechChoice(
        place: p.getString(_kPlace(kind)) == SpeechPlace.device.name ? SpeechPlace.device : SpeechPlace.server,
        model: model == null ? null : SpeechModel.fromJson(jsonDecode(model) as Map<String, dynamic>),
      );
    } catch (e) {
      debugPrint('[Speech] unreadable choice, the server does it: $e');
      return const SpeechChoice();
    }
  }

  static Future<void> save(SpeechKind kind, SpeechChoice c) async {
    final p = await SharedPreferences.getInstance();
    await p.setString(_kPlace(kind), c.place.name);
    final model = c.model;
    model == null ? await p.remove(_kModel(kind)) : await p.setString(_kModel(kind), jsonEncode(model.toJson()));
  }
}

/// The model files on this device. A file is checked against its SHA-256 while it arrives and only then gets its name,
/// so a file that is there with the right size is whole. Files that several models share are kept once.
class SpeechModelStore {
  SpeechModelStore({http.Client? client, Future<Directory> Function()? directory})
    : _http = client ?? http.Client(),
      _dir = directory ?? (() async => Directory('${(await getApplicationSupportDirectory()).path}/speech_models'));

  final http.Client _http;
  final Future<Directory> Function() _dir;

  Future<File> _file(SpeechModelFile f) async => File('${(await _dir()).path}/${f.name}');

  Future<bool> _has(SpeechModelFile f) async {
    final file = await _file(f);
    return await file.exists() && await file.length() == f.size;
  }

  Future<bool> installed(SpeechModel model) async => await missingBytes(model) == 0;

  /// What a download of [model] still has to bring: voices share most of their files.
  Future<int> missingBytes(SpeechModel model) async {
    var bytes = 0;
    for (final f in model.files) {
      if (!await _has(f)) bytes += f.size;
    }
    return bytes;
  }

  /// The folder the library loads the model from.
  Future<String> folder(SpeechModel model) async => (await _file(model.files.first)).parent.path;

  /// The folder the library looks for a voice's files in (they lie in several folders below it).
  Future<String> voicesFolder() async => '${(await _dir()).path}/tts';

  /// Downloads what is missing. [onProgress] gets 0..1; [cancelled] is asked between chunks. Finished files stay, so a
  /// download that stopped goes on from there.
  Future<void> download(SpeechModel model, {void Function(double)? onProgress, bool Function()? cancelled}) async {
    final total = await missingBytes(model);
    var done = 0;
    for (final f in model.files) {
      if (await _has(f)) continue;
      final before = done;
      await _fetch(f, (bytes) {
        if (cancelled?.call() ?? false) throw const SpeechDownloadCancelled();
        onProgress?.call((before + bytes) / total);
      });
      done += f.size;
      onProgress?.call(done / total);
    }
  }

  Future<void> _fetch(SpeechModelFile f, void Function(int bytes) onBytes) async {
    final target = await _file(f);
    await target.parent.create(recursive: true);
    final part = File('${target.path}.part');
    final request = http.Request('GET', Uri.parse(f.url))..followRedirects = false;
    final r = await _http.send(request).timeout(const Duration(seconds: 30));
    if (r.statusCode != 200) throw HttpException('The download server answered HTTP ${r.statusCode}.');
    final hash = _DigestSink();
    final hasher = sha256.startChunkedConversion(hash);
    final out = part.openWrite();
    var bytes = 0;
    try {
      await for (final chunk in r.stream.timeout(const Duration(seconds: 60))) {
        bytes += chunk.length;
        if (bytes > f.size) break; // not the file we asked for; the check below refuses it
        onBytes(bytes);
        hasher.add(chunk);
        out.add(chunk);
        await out.flush(); // keeps a fast download from piling up in memory
      }
      await out.close();
      hasher.close();
      if (bytes != f.size || '${hash.value}' != f.sha256Hex) {
        throw const FormatException('A downloaded file did not match its checksum and was not used.');
      }
      await part.rename(target.path);
    } catch (_) {
      await out.close();
      if (await part.exists()) await part.delete();
      rethrow;
    }
  }

  /// Frees the space of [model], except for files that a model in [others] on this device needs too.
  Future<void> delete(SpeechModel model, Iterable<SpeechModel> others) async {
    final needed = <String>{};
    for (final m in others) {
      if (m.id != model.id && await installed(m)) needed.addAll(m.files.map((f) => f.name));
    }
    for (final f in model.files) {
      final file = await _file(f);
      if (!needed.contains(f.name) && await file.exists()) await file.delete();
    }
  }
}

class _DigestSink implements Sink<Digest> {
  Digest? value;
  @override
  void add(Digest data) => value = data;
  @override
  void close() {}
}

/// The user stopped the download.
class SpeechDownloadCancelled implements Exception {
  const SpeechDownloadCancelled();
}

/// What the settings show: the models on offer, which are on this device, the running download and the choice.
/// One per server connection and kind ([SpeechModels.of]), so a download goes on when its screen is closed.
class SpeechModels extends ChangeNotifier {
  SpeechModels(this._load, {this.kind = SpeechKind.listening, SpeechModelStore? store, bool Function()? supported})
    : store = store ?? SpeechModelStore(),
      _supported = supported ?? deviceSpeechSupported;

  static final _byApi = Expando<Map<SpeechKind, SpeechModels>>();
  static SpeechModels of(ApiClient api, SpeechKind kind) => (_byApi[api] ??= {})[kind] ??= SpeechModels(
    () async => await api.get('/voice/device-models') as Map<String, dynamic>,
    kind: kind,
  );

  final SpeechKind kind;

  final Future<Map<String, dynamic>> Function() _load;
  final SpeechModelStore store;
  final bool Function() _supported;

  List<SpeechModel> all = const [];
  Set<String> installedIds = const {};

  /// How much a download of each model still has to bring.
  Map<String, int> missingBytes = const {};
  SpeechChoice choice = const SpeechChoice();
  bool loading = false;

  /// The model being downloaded and how far (0..1).
  String? downloadingId;
  double progress = 0;
  String? error;
  bool _cancel = false;

  late final bool supported = _supported();
  List<SpeechModel> get onDevice => [
    for (final m in all)
      if (installedIds.contains(m.id)) m,
  ];
  List<SpeechModel> get downloadable => [
    for (final m in all)
      if (!installedIds.contains(m.id)) m,
  ];

  /// Reads the choice and the files here, then asks the server what else there is.
  Future<void> refresh() async {
    loading = true;
    error = null;
    choice = await SpeechChoiceStore.load(kind);
    final chosen = choice.model;
    if (all.isEmpty && chosen != null) all = [chosen]; // shown even when the server cannot be asked
    await _scan();
    try {
      final j = await _load();
      final models = j[kind.list] as List?;
      if (models == null) {
        error = _tooOld; // it knows about listening on the device, not about speaking
      } else {
        all = [for (final m in models) SpeechModel.fromJson(m as Map<String, dynamic>)];
        await _scan();
      }
    } on ApiException catch (e) {
      error = e.statusCode == 404 ? _tooOld : 'Could not load the list of speech models.';
    } catch (e) {
      debugPrint('[Speech] model list: $e');
      error = 'Could not load the list of speech models.';
    }
    loading = false;
    notifyListeners();
  }

  static const _tooOld = 'This PAI server is too old for speech on the device. Update it to use this.';

  Future<void> _scan() async {
    final missing = <String, int>{};
    for (final m in all) {
      missing[m.id] = await store.missingBytes(m);
    }
    missingBytes = missing;
    installedIds = {
      for (final MapEntry(:key, :value) in missing.entries)
        if (value == 0) key,
    };
  }

  Future<void> _choose(SpeechChoice c) async {
    choice = c;
    await SpeechChoiceStore.save(kind, c);
    notifyListeners();
  }

  Future<void> setPlace(SpeechPlace place) => _choose(SpeechChoice(place: place, model: choice.model));

  /// Uses [model] on this device, downloading it first when it is not here yet. True when it is ready.
  Future<bool> use(SpeechModel model) async {
    if (downloadingId != null) return false;
    error = null;
    if (!installedIds.contains(model.id)) {
      _cancel = false;
      downloadingId = model.id;
      progress = 0;
      notifyListeners();
      try {
        await store.download(
          model,
          cancelled: () => _cancel,
          onProgress: (p) {
            if (p - progress < 0.01 && p < 1) return;
            progress = p;
            notifyListeners();
          },
        );
      } on SpeechDownloadCancelled {
        return false;
      } on FormatException catch (e) {
        error = e.message;
        return false;
      } catch (e) {
        debugPrint('[Speech] download: $e');
        error = 'The download stopped. Try again to go on from there.';
        return false;
      } finally {
        downloadingId = null;
        await _scan();
        notifyListeners();
      }
    }
    await _choose(SpeechChoice(place: SpeechPlace.device, model: model));
    return true;
  }

  void cancelDownload() => _cancel = true;

  /// Removes a model from this device. Deleting the one in use makes the server do it again.
  Future<void> delete(SpeechModel model) async {
    await store.delete(model, all);
    if (choice.model?.id == model.id) await _choose(const SpeechChoice());
    await _scan();
    notifyListeners();
  }
}

/// Starts listening on this device, or returns null when the server should listen.
typedef SpeechListenerOpener = Future<SpeechListener?> Function(VoicePause pause);

/// The library is in the app for Android and Linux.
bool deviceSpeechSupported() {
  if (!Platform.isAndroid && !Platform.isLinux) return false;
  try {
    openMoonshine();
    return true;
  } on MoonshineException {
    return false;
  }
}

/// [SpeechListenerOpener] for the user's saved choice.
Future<SpeechListener?> openChosenListener(VoicePause pause) async {
  final choice = await SpeechChoiceStore.load(SpeechKind.listening);
  final model = choice.model;
  if (choice.place != SpeechPlace.device || model == null) return null;
  final store = SpeechModelStore();
  if (!await store.installed(model)) {
    throw const MoonshineException('The speech model is no longer on this device.');
  }
  return MoonshineListener.start(modelDir: await store.folder(model), arch: model.arch, pause: pause);
}

/// Loads this device's voice, or returns null when the server should speak.
typedef SpeechSpeakerOpener = Future<SpeechSpeaker?> Function();

/// [SpeechSpeakerOpener] for the user's saved choice.
Future<SpeechSpeaker?> openChosenSpeaker() async {
  final choice = await SpeechChoiceStore.load(SpeechKind.speaking);
  final voice = choice.model;
  if (choice.place != SpeechPlace.device || voice == null) return null;
  final store = SpeechModelStore();
  if (!await store.installed(voice)) throw const MoonshineException('The voice is no longer on this device.');
  return MoonshineSpeaker.start(folder: await store.voicesFolder(), voice: voice.id, language: voice.language);
}
