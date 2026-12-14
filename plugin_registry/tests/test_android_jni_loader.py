"""The Android JNI loader (frontend/android/app/src/main/cpp/native_loader.cpp) run for real on a desktop JVM.

The file is built with g++ against the JDK's jni.h and a stub <android/log.h>, then driven from a small Java class that
declares the same native methods as the app's Kotlin classes (com.pai.agent.plugins.DynamicLoader / CAbiPluginModule).
This proves the C++ side of plugin ABI 2 on Android (version check, typed JSON in, JSON + blob arrays out, caps). The
Kotlin side (NativeResults.kt, PluginChannel.kt) is NOT run here: there is no Gradle/NDK in this environment.
Skipped without g++ or a JDK.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

REG = Path(__file__).resolve().parents[1]
ROOT = REG.parent
JNI_CPP = ROOT / "frontend/android/app/src/main/cpp/native_loader.cpp"


def _jdk() -> Path | None:
    javac = shutil.which("javac")
    if not javac:
        return None
    home = Path(javac).resolve().parent.parent
    return home if (home / "include/jni.h").is_file() else None


pytestmark = pytest.mark.skipif(shutil.which("g++") is None or _jdk() is None, reason="g++ or a JDK is not installed")

HARNESS = r"""
package com.pai.agent.plugins;
public class Harness {
    static class DynamicLoader { native long nativeCreateModule(String path); }
    static class Module { native Object[] nativeInvoke(long h, String cap, String params); }
    public static void main(String[] a) throws Exception {
        System.load(a[0]);
        com.pai.agent.plugins.DynamicLoader loader = new com.pai.agent.plugins.DynamicLoader();
        long h = loader.nativeCreateModule(a[1]);
        System.out.println("HANDLE " + (h > 0 ? "ok" : String.valueOf(h)));
        if (h <= 0) return;
        com.pai.agent.plugins.CAbiPluginModule m = new com.pai.agent.plugins.CAbiPluginModule();
        Object[] r = m.nativeInvoke(h, a[2], a[3]);
        System.out.println("JSON " + r[0]);
        String[] names = (String[]) r[1];
        String[] mimes = (String[]) r[2];
        byte[][] data = (byte[][]) r[3];
        for (int i = 0; i < names.length; i++) {
            StringBuilder hex = new StringBuilder();
            for (byte b : data[i]) hex.append(String.format("%02x", b));
            System.out.println("BLOB " + names[i] + " " + mimes[i] + " " + hex);
        }
    }
}
"""
LOADER_JAVA = "package com.pai.agent.plugins;\npublic class DynamicLoader { public native long nativeCreateModule(String p); }\n"
MODULE_JAVA = ("package com.pai.agent.plugins;\npublic class CAbiPluginModule "
               "{ public native Object[] nativeInvoke(long h, String c, String p); }\n")


@pytest.fixture(scope="module")
def jvm(tmp_path_factory):
    d = tmp_path_factory.mktemp("jni")
    jdk = _jdk()
    (d / "android").mkdir()
    (d / "android/log.h").write_text("#pragma once\n#define ANDROID_LOG_ERROR 6\n"
                                     "inline int __android_log_print(int, const char*, const char*, ...) { return 0; }\n")
    flags = ["-std=c++17", "-Wall", "-fPIC", "-I", str(d), "-I", str(jdk / "include"), "-I", str(jdk / "include/linux"),
             "-I", str(REG / "interface/c"), "-I", str(REG / "shared"), "-I", str(REG / "shared/third_party")]
    subprocess.run(["g++", *flags, "-shared", str(JNI_CPP), "-o", str(d / "libhost.so"), "-ldl"], check=True)
    subprocess.run(["g++", *flags, "-shared", str(REG / "tests/cabi/echo_plugin.cpp"), "-o", str(d / "v2.so")], check=True)
    (d / "v1.cc").write_text('extern "C" int pai_plugin_module_create() { return 0; }\n')
    subprocess.run(["g++", "-shared", "-fPIC", str(d / "v1.cc"), "-o", str(d / "v1.so")], check=True)
    src = d / "src/com/pai/agent/plugins"
    src.mkdir(parents=True)
    (src / "Harness.java").write_text(HARNESS)
    (src / "DynamicLoader.java").write_text(LOADER_JAVA)
    (src / "CAbiPluginModule.java").write_text(MODULE_JAVA)
    subprocess.run(["javac", "-d", str(d / "classes"), *map(str, src.glob("*.java"))], check=True, capture_output=True)

    def run(lib, cap="contract.echo", params="{}"):
        out = subprocess.run([str(jdk / "bin/java"), "-cp", str(d / "classes"), "com.pai.agent.plugins.Harness",
                              str(d / "libhost.so"), str(d / lib), cap, params], capture_output=True, text=True, check=True).stdout
        lines = out.splitlines()
        res = {"handle": lines[0].split(" ", 1)[1], "blobs": []}
        for ln in lines[1:]:
            if ln.startswith("JSON "):
                res["result"] = json.loads(ln[5:])
            elif ln.startswith("BLOB "):
                _, name, mime, hexs = (ln.split(" ") + [""])[:4]
                res["blobs"].append((name, mime, bytes.fromhex(hexs)))
        return res
    return run


def test_typed_result(jvm):
    r = jvm("v2.so", "contract.sum", '{"a": 2, "b": 3}')
    assert r["handle"] == "ok" and r["result"]["sum"] == 5 and r["result"]["ok"] is True


def test_blob_bytes_come_back_beside_the_json(jvm):
    r = jvm("v2.so", "contract.blob", '{"bytes": [0, 255, 10, 128]}')
    assert r["result"]["data"] == {"$blob": "payload"}
    assert r["blobs"] == [("payload", "application/octet-stream", bytes([0, 255, 10, 128]))]


def test_blob_over_the_cap_is_a_failure_without_blobs(jvm):
    r = jvm("v2.so", "contract.blob", '{"size": 9000000}')
    assert r["result"]["ok"] is False and r["result"]["error"] == "blob_too_large" and r["blobs"] == []


def test_abi1_library_is_refused_with_the_sentinel(jvm):
    assert jvm("v1.so")["handle"] == "-2"
