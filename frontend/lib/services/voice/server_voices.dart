import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;

import '../../core/api/api_client.dart';
import 'audio_io.dart';
import 'voice_controller.dart';

/// A voice the PAI server can speak with.
class ServerVoice {
  final String id;
  final String label;

  /// False: the server downloads it when it is first used.
  final bool installed;
  const ServerVoice(this.id, this.label, {this.installed = true});

  factory ServerVoice.fromJson(Map<String, dynamic> j) =>
      ServerVoice(j['value'] as String, j['label'] as String, installed: j['installed'] != false);
}

/// The user's choice of the server's voice (`/voice/voices`, the same one as on the web Settings page: it is saved on
/// the account, so it follows the user to every device).
class ServerVoices extends ChangeNotifier {
  ServerVoices(this._api, {AudioOutput Function()? player, this.retryEvery = const Duration(milliseconds: 2500)})
    : _newPlayer = player ?? createAudioOutput;

  static final _byApi = Expando<ServerVoices>();
  static ServerVoices of(ApiClient api) => _byApi[api] ??= ServerVoices(api);

  final ApiClient _api;
  final AudioOutput Function() _newPlayer;
  final Duration retryEvery;
  AudioOutput? _player;

  List<ServerVoice> all = const [];

  /// The voice the server uses for this user now.
  String current = '';

  /// False when an administrator chose the voice for everyone, or the server's engine has only one.
  bool canChoose = false;

  /// Samples are free on this server.
  bool canPlay = false;

  /// The server knows about voices (it has voice at all).
  bool available = false;

  /// Something the user should read: a failure, or that a voice is being prepared.
  String? note;
  bool failed = false;
  bool playing = false;

  Future<void> refresh() => _update(() => _api.get('/voice/voices'));

  Future<bool> choose(String voice) => _update(() => _api.put('/voice/voices', {'voice': voice}));

  Future<bool> _update(Future<dynamic> Function() ask) async {
    _say(null);
    try {
      final j = await ask() as Map<String, dynamic>;
      all = [for (final v in j['voices'] as List) ServerVoice.fromJson(v as Map<String, dynamic>)];
      current = j['current'] as String? ?? '';
      canChoose = j['can_choose'] == true;
      canPlay = j['preview'] == true;
      available = true;
      _say(j['status'] == 'preparing' ? _preparing : null);
      return true;
    } on ApiException catch (e) {
      if (e.statusCode == 404 || e.statusCode == 503) {
        available = false; // no voice on this server
        notifyListeners();
      } else {
        _say('Could not change the voice.', failed: true);
      }
    } catch (e) {
      debugPrint('[Voice] server voices: $e');
      _say('Could not reach the PAI server.', failed: true);
    }
    return false;
  }

  static const _preparing = 'Getting that voice ready…';

  void _say(String? text, {bool failed = false}) {
    note = text;
    this.failed = failed;
    notifyListeners();
  }

  /// Plays a short sample of the current voice. A voice the server is still downloading is asked for again for a while.
  Future<void> play() async {
    if (playing) return;
    if (VoiceController.live) return _say('Samples can be played after the call.', failed: true);
    playing = true;
    _say(null);
    try {
      for (var i = 0; i < 20; i++) {
        final request = http.Request('POST', _api.urlFor('/voice/voices/sample'))
          ..body = jsonEncode({'voice': current});
        final r = await _api.send(request);
        if (r.statusCode == 200) {
          _say(null);
          return await _sound(r.bodyBytes);
        }
        if (r.statusCode != 202 && r.statusCode != 429) {
          return _say('That voice could not be played.', failed: true);
        }
        if (r.statusCode == 202) _say(_preparing);
        await Future<void>.delayed(retryEvery);
      }
      _say('The voice is still downloading. Try again in a minute.', failed: true);
    } catch (e) {
      debugPrint('[Voice] sample: $e');
      _say('Could not reach the PAI server.', failed: true);
    } finally {
      playing = false;
      notifyListeners();
    }
  }

  /// [wav] is the server's own plain 44-byte-header PCM16 mono file.
  Future<void> _sound(Uint8List wav) async {
    if (wav.length <= 44 || VoiceController.live) return;
    final player = _player ??= _newPlayer();
    await player.configure(ByteData.sublistView(wav).getUint32(24, Endian.little));
    player
      ..feed(Uint8List.sublistView(wav, 44))
      ..endResponse();
  }
}
