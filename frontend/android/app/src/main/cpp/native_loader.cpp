// android/app/src/main/cpp/native_loader.cpp
#include <jni.h>
#include <dlfcn.h>
#include <android/log.h>

#include <cstddef>
#include <cstring>
#include <string>
#include <vector>

#include "pai_plugin_abi.h"

#define LOG_TAG "PAI-Loader"
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, LOG_TAG, __VA_ARGS__)

namespace {

struct LoadedModule {
    void* dl = nullptr;
    pai_plugin_module_t* mod = nullptr;
    pai_plugin_destroy_fn destroy = nullptr;
};

}  // namespace

// Return codes of nativeCreateModule besides a real handle (a pointer, always > 0): the Kotlin side maps them.
constexpr jlong kLoadFailed = 0;       // dlopen failed, or the module could not be created
constexpr jlong kAbiUnsupported = -2;  // not plugin C ABI 2 (an ABI 1 library has no pai_plugin_abi_version)

extern "C" JNIEXPORT jlong JNICALL
Java_com_pai_agent_plugins_DynamicLoader_nativeCreateModule(
    JNIEnv* env, jobject /*thiz*/, jstring path) {

    if (!path) return kLoadFailed;
    const char* cpath = env->GetStringUTFChars(path, nullptr);
    if (!cpath) return kLoadFailed;

    void* dl = dlopen(cpath, RTLD_NOW | RTLD_LOCAL);
    env->ReleaseStringUTFChars(path, cpath);

    if (!dl) {
        const char* e = dlerror();
        LOGE("dlopen failed: %s", e ? e : "unknown");
        return kLoadFailed;
    }

    // The version symbol comes FIRST: a library without it (every ABI 1 library) never gets a create call.
    auto version = reinterpret_cast<pai_plugin_abi_version_fn>(dlsym(dl, "pai_plugin_abi_version"));
    if (!version || version() != PAI_PLUGIN_ABI_VERSION) {
        LOGE("abi_unsupported: plugin reports %d, host runs %d", version ? version() : 1, PAI_PLUGIN_ABI_VERSION);
        dlclose(dl);
        return kAbiUnsupported;
    }

    auto create = reinterpret_cast<pai_plugin_create_fn>(
        dlsym(dl, "pai_plugin_module_create"));
    auto destroy = reinterpret_cast<pai_plugin_destroy_fn>(
        dlsym(dl, "pai_plugin_module_destroy"));

    if (!create || !destroy) {
        LOGE("missing create/destroy symbols");
        dlclose(dl);
        return kLoadFailed;
    }

    pai_plugin_module_t* mod = create();
    if (!mod) {
        LOGE("create returned null");
        dlclose(dl);
        return kLoadFailed;
    }

    if (mod->abi_version != PAI_PLUGIN_ABI_VERSION) {
        LOGE("abi_unsupported: module reports %d, host runs %d", mod->abi_version, PAI_PLUGIN_ABI_VERSION);
        destroy(mod);
        dlclose(dl);
        return kAbiUnsupported;
    }

    auto* loaded = new LoadedModule{dl, mod, destroy};
    return reinterpret_cast<jlong>(loaded);
}

extern "C" JNIEXPORT void JNICALL
Java_com_pai_agent_plugins_DynamicLoader_nativeDestroyModule(
    JNIEnv*, jobject, jlong handle) {

    if (handle == 0) return;
    auto* loaded = reinterpret_cast<LoadedModule*>(handle);
    if (loaded->mod && loaded->destroy) loaded->destroy(loaded->mod);
    if (loaded->dl) dlclose(loaded->dl);
    delete loaded;
}

extern "C" JNIEXPORT jstring JNICALL
Java_com_pai_agent_plugins_CAbiPluginModule_nativeName(
    JNIEnv* env, jobject, jlong handle) {

    if (handle == 0) return env->NewStringUTF("");
    auto* loaded = reinterpret_cast<LoadedModule*>(handle);
    const char* n = loaded->mod->name();
    return env->NewStringUTF(n ? n : "");
}

extern "C" JNIEXPORT jobjectArray JNICALL
Java_com_pai_agent_plugins_CAbiPluginModule_nativeCapabilities(
    JNIEnv* env, jobject, jlong handle) {

    if (handle == 0) {
        return env->NewObjectArray(0, env->FindClass("java/lang/String"), nullptr);
    }
    auto* loaded = reinterpret_cast<LoadedModule*>(handle);
    size_t n = 0;
    const char* const* caps = loaded->mod->capabilities(&n);

    jclass stringClass = env->FindClass("java/lang/String");
    jobjectArray arr = env->NewObjectArray(static_cast<jsize>(n), stringClass, nullptr);
    for (size_t i = 0; i < n; ++i) {
        jstring s = env->NewStringUTF(caps[i] ? caps[i] : "");
        env->SetObjectArrayElement(arr, static_cast<jsize>(i), s);
        env->DeleteLocalRef(s);
    }
    return arr;
}

extern "C" JNIEXPORT jobjectArray JNICALL
Java_com_pai_agent_plugins_CAbiPluginModule_nativePermissions(
    JNIEnv* env, jobject, jlong handle) {

    if (handle == 0) {
        return env->NewObjectArray(0, env->FindClass("java/lang/String"), nullptr);
    }
    auto* loaded = reinterpret_cast<LoadedModule*>(handle);
    size_t n = 0;
    const char* const* ps = loaded->mod->permissions(&n);

    jclass stringClass = env->FindClass("java/lang/String");
    jobjectArray arr = env->NewObjectArray(static_cast<jsize>(n), stringClass, nullptr);
    for (size_t i = 0; i < n; ++i) {
        jstring s = env->NewStringUTF(ps[i] ? ps[i] : "");
        env->SetObjectArrayElement(arr, static_cast<jsize>(i), s);
        env->DeleteLocalRef(s);
    }
    return arr;
}

namespace {

std::string FailureJson(const char* code, const char* message) {
    return std::string("{\"ok\":false,\"error\":\"") + code + "\",\"message\":\"" + message + "\"}";
}

jobjectArray NewStringArray(JNIEnv* env, jsize n) {
    return env->NewObjectArray(n, env->FindClass("java/lang/String"), nullptr);
}

// The Kotlin side gets Object[]{ String resultJson, String[] blobNames, String[] blobMimeTypes, byte[][] blobData }.
// Blob bytes are copied out of the plugin's memory here, then the plugin's result is freed once (it owns it).
jobjectArray MakeReply(JNIEnv* env, const std::string& json,
                       const std::vector<std::string>& names, const std::vector<std::string>& mimes,
                       const std::vector<std::vector<jbyte>>& data) {
    jclass objectClass = env->FindClass("java/lang/Object");
    jobjectArray reply = env->NewObjectArray(4, objectClass, nullptr);
    jstring jjson = env->NewStringUTF(json.c_str());
    env->SetObjectArrayElement(reply, 0, jjson);
    env->DeleteLocalRef(jjson);

    const jsize n = static_cast<jsize>(names.size());
    jobjectArray jnames = NewStringArray(env, n);
    jobjectArray jmimes = NewStringArray(env, n);
    jobjectArray jdata = env->NewObjectArray(n, env->FindClass("[B"), nullptr);
    for (jsize i = 0; i < n; ++i) {
        jstring a = env->NewStringUTF(names[i].c_str());
        jstring b = env->NewStringUTF(mimes[i].c_str());
        env->SetObjectArrayElement(jnames, i, a);
        env->SetObjectArrayElement(jmimes, i, b);
        env->DeleteLocalRef(a);
        env->DeleteLocalRef(b);
        jbyteArray bytes = env->NewByteArray(static_cast<jsize>(data[i].size()));
        if (!data[i].empty())
            env->SetByteArrayRegion(bytes, 0, static_cast<jsize>(data[i].size()), data[i].data());
        env->SetObjectArrayElement(jdata, i, bytes);
        env->DeleteLocalRef(bytes);
    }
    env->SetObjectArrayElement(reply, 1, jnames);
    env->SetObjectArrayElement(reply, 2, jmimes);
    env->SetObjectArrayElement(reply, 3, jdata);
    return reply;
}

}  // namespace

// Plugin C ABI 2: [paramsJson] is one JSON object, the reply is the result JSON plus blobs (see MakeReply).
extern "C" JNIEXPORT jobjectArray JNICALL
Java_com_pai_agent_plugins_CAbiPluginModule_nativeInvoke(
    JNIEnv* env, jobject, jlong handle, jstring capability, jstring paramsJson) {

    if (handle <= 0) return MakeReply(env, FailureJson("module_not_loaded", "The plugin is not loaded"), {}, {}, {});
    auto* loaded = reinterpret_cast<LoadedModule*>(handle);

    const char* ccap = capability ? env->GetStringUTFChars(capability, nullptr) : nullptr;
    const char* cparams = paramsJson ? env->GetStringUTFChars(paramsJson, nullptr) : nullptr;
    pai_result_t out{};
    const int rc = loaded->mod->invoke(ccap ? ccap : "", cparams ? cparams : "{}", &out);
    (void)rc;  // the JSON says the same (ok: false); the host reads it, not the code
    if (capability && ccap) env->ReleaseStringUTFChars(capability, ccap);
    if (paramsJson && cparams) env->ReleaseStringUTFChars(paramsJson, cparams);

    std::string json = out.json ? out.json : "";
    std::vector<std::string> names, mimes;
    std::vector<std::vector<jbyte>> data;
    size_t total = 0;
    bool too_big = json.size() > PAI_MAX_RESULT_JSON_BYTES;
    for (size_t i = 0; !too_big && out.blobs && i < out.blob_count; ++i) {
        const pai_blob_t& b = out.blobs[i];
        total += b.length;
        if (i >= PAI_MAX_BLOBS_PER_RESULT || b.length > PAI_MAX_BLOB_BYTES || total > PAI_MAX_RESULT_BLOB_BYTES) {
            too_big = true;
            break;
        }
        names.emplace_back(b.name ? b.name : "");
        mimes.emplace_back(b.mime_type ? b.mime_type : "");
        const jbyte* p = reinterpret_cast<const jbyte*>(b.data);
        data.emplace_back(p, p + b.length);
    }
    if (loaded->mod->free_result) loaded->mod->free_result(&out);

    if (too_big) {
        return MakeReply(env, FailureJson("blob_too_large", "The plugin returned more data than a result may carry"), {}, {}, {});
    }
    return MakeReply(env, json, names, mimes, data);
}
