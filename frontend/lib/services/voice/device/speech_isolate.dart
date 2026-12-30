import 'dart:async';
import 'dart:isolate';

import 'moonshine_ffi.dart' show MoonshineException;

/// A worker isolate that holds a loaded speech model, so its blocking work never stops the screen. It reports [E]s.
///
/// The worker's entry point answers once with [SpeechWorkerPort.ready] or [SpeechWorkerPort.refuse], and calls
/// [SpeechWorkerPort.closed] after it was told to [close] and has freed the model.
class SpeechIsolate<E extends Object> {
  SpeechIsolate._(this._isolate, this._toWorker, this._fromWorker, Stream<Object?> messages, E Function() onCrash) {
    _sub = messages.listen((m) {
      if (m == _closed && !_done.isCompleted) _done.complete();
      if (_events.isClosed) return;
      if (m is E) _events.add(m);
      if (m is List) _events.add(onCrash()); // an uncaught error in the worker
    });
  }

  static const _closed = 'closed';

  final Isolate _isolate;
  final SendPort _toWorker;
  final ReceivePort _fromWorker;
  late final StreamSubscription<Object?> _sub;
  final _events = StreamController<E>.broadcast();
  final _done = Completer<void>();

  /// Throws [MoonshineException] when the worker refuses to start.
  static Future<SpeechIsolate<E>> start<E extends Object, S>(
    void Function((SpeechWorkerPort, S)) entry,
    S setup, {
    required E Function() onCrash,
  }) async {
    final port = ReceivePort();
    final messages = port.asBroadcastStream();
    final first = messages.first;
    final isolate = await Isolate.spawn(
      entry,
      (SpeechWorkerPort._(port.sendPort), setup),
      onError: port.sendPort,
      debugName: 'speech',
    );
    final reply = await first;
    if (reply is SendPort) return SpeechIsolate._(isolate, reply, port, messages, onCrash);
    port.close();
    isolate.kill();
    throw MoonshineException(reply is String ? reply : 'Speech on this device could not start.');
  }

  Stream<E> get events => _events.stream;

  void send(Object message) => _toWorker.send(message);

  Future<void> close() async {
    if (_events.isClosed) return;
    unawaited(_events.close());
    _toWorker.send(const SpeechWorkerClose());
    // The worker frees the model itself; it is only cut off when it does not answer.
    await _done.future.timeout(const Duration(seconds: 3), onTimeout: () {});
    await _sub.cancel();
    _fromWorker.close();
    _isolate.kill();
  }
}

/// Tells the worker to free its model and end.
class SpeechWorkerClose {
  const SpeechWorkerClose();
}

/// The worker's side of a [SpeechIsolate].
class SpeechWorkerPort {
  const SpeechWorkerPort._(this._toMain);
  final SendPort _toMain;

  void ready(ReceivePort messages) => _toMain.send(messages.sendPort);
  void refuse(String why) => _toMain.send(why);
  void report(Object event) => _toMain.send(event);
  void closed() => _toMain.send(SpeechIsolate._closed);
}
