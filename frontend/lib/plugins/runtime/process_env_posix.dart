import 'dart:ffi';

import 'package:ffi/ffi.dart';

typedef _SetenvC = Int32 Function(Pointer<Utf8>, Pointer<Utf8>, Int32);
typedef _SetenvDart = int Function(Pointer<Utf8>, Pointer<Utf8>, int);
typedef _UnsetenvC = Int32 Function(Pointer<Utf8>);
typedef _UnsetenvDart = int Function(Pointer<Utf8>);

/// Sets [name] for this process, or removes it when [value] is null (`Platform.environment` is read-only, and is a copy
/// that does not change). Throws when the C library refuses, so a folder rule never silently fails to apply.
void setProcessEnv(String name, String? value) {
  final libc = DynamicLibrary.process();
  final result = using((arena) {
    final key = name.toNativeUtf8(allocator: arena);
    if (value == null) return libc.lookupFunction<_UnsetenvC, _UnsetenvDart>('unsetenv')(key);
    return libc.lookupFunction<_SetenvC, _SetenvDart>('setenv')(key, value.toNativeUtf8(allocator: arena), 1);
  });
  if (result != 0) throw StateError('could not set $name');
}
