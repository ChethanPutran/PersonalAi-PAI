# Release builds are shrunk and renamed by R8. Plugins are DEX files downloaded at run time and compiled against names
# that only the HOST app provides, so those names must survive exactly as written. Without these rules the plugin's
# class cannot be defined and loading fails with "Didn't find class com.pai.plugins.<id>.<Plugin> on path DexPathList".

# The plugin interface every Kotlin plugin implements (module :plugin-api).
-keep class com.pai.plugin.api.** { *; }
-keep interface com.pai.plugin.api.** { *; }

# The loader and the native (JNI) bridge: reached by name from native code and by the plugin channel.
-keep class com.pai.agent.** { *; }
-keepclasseswithmembernames class * { native <methods>; }

# Libraries plugins link against but the app may not use itself (all 23 registry plugins use these).
-keep class kotlin.** { *; }
-keep class kotlinx.coroutines.** { *; }
-dontwarn kotlin.**
-dontwarn kotlinx.coroutines.**

# Wake word and voice: the ONNX runtime's native library finds its Java classes by their real names through JNI, and
# R8 renamed them in the first release APK (no ai.onnxruntime.* class survived under its own name). Keep them.
-keep class ai.onnxruntime.** { *; }
-dontwarn ai.onnxruntime.**
