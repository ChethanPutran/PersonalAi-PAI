// Sets a variable of THIS process, where a native plugin reads it with getenv(). Not available on the web.
export 'process_env_stub.dart' if (dart.library.ffi) 'process_env_posix.dart';
