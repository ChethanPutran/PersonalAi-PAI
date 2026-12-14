#pragma once
// Shared runtime for native C++ plugins, C ABI v2 (typed JSON in and out, binary blobs on the side).
// Contract: interface/CONTRACT.md. Design: design_docs/02_plugin_system/native_abi_v2.md (PAI-PLG-016).
//
// A plugin implements ONE dispatch function:
//
//     pai::plugin::Json Dispatch(const std::string &capability, const pai::plugin::Json &params, std::string &error);
//
// It returns the result object (real JSON types: numbers, booleans, null, arrays, objects) and reports a failure by
// setting `error` to "snake_case_code" or "snake_case_code: detail"; it may still return extra fields (hint, ...).
// The runtime makes every result uniform in ONE place: adds `ok`, a snake_case `error` and a `message`, turns an
// exception into `device_error` (a bad parameter type into `bad_parameter`), caps sizes, and never lets
// invalid UTF-8 break the JSON. Binary data is attached with AttachBlob(), never put in the JSON.
#include "pai_plugin_abi.h"
#include "third_party/nlohmann/json.hpp"

#include <cctype>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <new>
#include <stdexcept>
#include <string>
#include <vector>

namespace pai::plugin
{

    using Json = nlohmann::json;

    // A parameter has the wrong type or an unusable value: the runtime answers `bad_parameter`.
    struct BadParameter : std::runtime_error
    {
        using std::runtime_error::runtime_error;
    };

    struct Blob
    {
        std::string name;
        std::string mime_type;
        std::vector<unsigned char> data;
    };

    using DispatchFn = Json (*)(
        const std::string &capability,
        const Json &params,
        std::string &error);

    struct Descriptor
    {
        const char *name;
        std::vector<const char *> capabilities;
        std::vector<const char *> permissions;
        DispatchFn dispatch;
    };

    namespace detail
    {
        inline const Descriptor *&desc_ref()
        {
            static const Descriptor *d = nullptr;
            return d;
        }

        // The blobs of the call being served (one call per thread at a time).
        inline std::vector<Blob> *&blob_sink()
        {
            static thread_local std::vector<Blob> *sink = nullptr;
            return sink;
        }
    } // namespace detail

    // ---- Typed parameter access. A missing or null key gives `def`; a present value of the wrong type throws
    // BadParameter ("`count` must be an integer"), which the runtime turns into a `bad_parameter` result. ----------
    inline bool Has(const Json &p, const char *key)
    {
        auto it = p.find(key);
        return it != p.end() && !it->is_null();
    }

    inline std::string Str(const Json &p, const char *key, const std::string &def = "")
    {
        if (!Has(p, key))
            return def;
        const Json &v = p.at(key);
        if (!v.is_string())
            throw BadParameter(std::string("`") + key + "` must be a string");
        return v.get<std::string>();
    }

    inline int64_t Int(const Json &p, const char *key, int64_t def = 0)
    {
        if (!Has(p, key))
            return def;
        const Json &v = p.at(key);
        if (v.is_number_integer())
            return v.get<int64_t>();
        if (v.is_number_float())
        {
            const double d = v.get<double>();
            if (d == static_cast<double>(static_cast<int64_t>(d)))
                return static_cast<int64_t>(d);
        }
        throw BadParameter(std::string("`") + key + "` must be an integer");
    }

    inline double Num(const Json &p, const char *key, double def = 0)
    {
        if (!Has(p, key))
            return def;
        const Json &v = p.at(key);
        if (!v.is_number())
            throw BadParameter(std::string("`") + key + "` must be a number");
        return v.get<double>();
    }

    inline bool Bool(const Json &p, const char *key, bool def = false)
    {
        if (!Has(p, key))
            return def;
        const Json &v = p.at(key);
        if (!v.is_boolean())
            throw BadParameter(std::string("`") + key + "` must be true or false");
        return v.get<bool>();
    }

    // A list of strings (missing = empty).
    inline std::vector<std::string> StrList(const Json &p, const char *key)
    {
        std::vector<std::string> out;
        if (!Has(p, key))
            return out;
        const Json &v = p.at(key);
        if (!v.is_array())
            throw BadParameter(std::string("`") + key + "` must be a list of strings");
        for (const auto &e : v)
        {
            if (!e.is_string())
                throw BadParameter(std::string("`") + key + "` must be a list of strings");
            out.push_back(e.get<std::string>());
        }
        return out;
    }

    // Attach binary data to the result being built and get the JSON reference to put in the result:
    //     result["image"] = AttachBlob("frame", "image/png", bytes);   // -> {"$blob": "frame"}
    inline Json AttachBlob(const std::string &name, const std::string &mime_type, std::vector<unsigned char> data)
    {
        auto *sink = detail::blob_sink();
        if (!sink)
            throw std::logic_error("AttachBlob called outside a capability call");
        for (const auto &b : *sink)
            if (b.name == name)
                throw std::logic_error("duplicate blob name: " + name);
        sink->push_back(Blob{name, mime_type, std::move(data)});
        return Json{{"$blob", name}};
    }

    namespace detail
    {
        inline char *Dup(const std::string &s)
        {
            char *p = static_cast<char *>(std::malloc(s.size() + 1));
            if (!p)
                throw std::bad_alloc();
            std::memcpy(p, s.c_str(), s.size() + 1);
            return p;
        }

        inline void FreeResult(pai_result_t *r)
        {
            if (!r)
                return;
            std::free(r->json);
            for (size_t i = 0; i < r->blob_count && r->blobs; ++i)
            {
                std::free(const_cast<char *>(r->blobs[i].name));
                std::free(const_cast<char *>(r->blobs[i].mime_type));
                std::free(const_cast<unsigned char *>(r->blobs[i].data));
            }
            std::free(r->blobs);
            r->json = nullptr;
            r->blobs = nullptr;
            r->blob_count = 0;
        }

        // Compact JSON; invalid UTF-8 (shell output, file names) is replaced, never thrown on.
        inline std::string Dump(const Json &j)
        {
            return j.dump(-1, ' ', false, Json::error_handler_t::replace);
        }

        inline void ToAbi(const Json &value, const std::vector<Blob> &blobs, pai_result_t *out)
        {
            out->json = nullptr;
            out->blobs = nullptr;
            out->blob_count = 0;
            out->json = Dup(Dump(value));
            if (blobs.empty())
                return;
            // calloc: entries not yet filled hold null pointers, which free() accepts.
            auto *arr = static_cast<pai_blob_t *>(std::calloc(blobs.size(), sizeof(pai_blob_t)));
            if (!arr)
                throw std::bad_alloc();
            out->blobs = arr;
            out->blob_count = blobs.size();
            for (size_t i = 0; i < blobs.size(); ++i)
            {
                arr[i].name = Dup(blobs[i].name);
                arr[i].mime_type = Dup(blobs[i].mime_type);
                auto *d = static_cast<unsigned char *>(std::malloc(blobs[i].data.empty() ? 1 : blobs[i].data.size()));
                if (!d)
                    throw std::bad_alloc();
                if (!blobs[i].data.empty())
                    std::memcpy(d, blobs[i].data.data(), blobs[i].data.size());
                arr[i].data = d;
                arr[i].length = blobs[i].data.size();
            }
        }

        inline const char *Name()
        {
            auto *d = desc_ref();
            return d ? d->name : "";
        }

        inline const char *const *Capabilities(size_t *n)
        {
            auto *d = desc_ref();
            if (!d)
            {
                *n = 0;
                return nullptr;
            }
            *n = d->capabilities.size();
            return d->capabilities.data();
        }

        inline const char *const *Permissions(size_t *n)
        {
            auto *d = desc_ref();
            if (!d)
            {
                *n = 0;
                return nullptr;
            }
            *n = d->permissions.size();
            return d->permissions.data();
        }

        // ---- Result contract (interface/CONTRACT.md) -------------------------------------------------
        // Every result carries a boolean "ok"; every failure carries a snake_case "error" code and a human
        // "message". Plugins only have to set `error` (e.g. "missing_required_param: content") and may return a
        // richer object; this makes the shape uniform for all of them in ONE place.

        // "outputPath outside" / "Not Found!" / "missing url" -> snake_case code. Valid codes pass unchanged.
        inline std::string ToCode(const std::string &in)
        {
            std::string s;
            for (unsigned char c : in)
            {
                if (std::isupper(c))
                {
                    if (!s.empty() && s.back() != '_')
                        s.push_back('_');
                    s.push_back(static_cast<char>(std::tolower(c)));
                }
                else if (std::isalnum(c))
                    s.push_back(static_cast<char>(c));
                else if (!s.empty() && s.back() != '_')
                    s.push_back('_');
            }
            while (!s.empty() && s.back() == '_')
                s.pop_back();
            return s.empty() ? "device_error" : s;
        }

        inline std::string Humanize(const std::string &code)
        {
            std::string s = code;
            for (auto &c : s)
                if (c == '_')
                    c = ' ';
            if (!s.empty())
                s[0] = static_cast<char>(std::toupper(static_cast<unsigned char>(s[0])));
            return s;
        }

        inline bool NonEmptyString(const Json &r, const char *key)
        {
            auto it = r.find(key);
            return it != r.end() && it->is_string() && !it->get<std::string>().empty();
        }

        // `raw` is what the plugin put in `error`: "code" or "code: detail".
        inline void NormalizeFailure(Json &r, const std::string &raw, const std::string &capability)
        {
            std::string code_raw = raw, detail;
            auto p = raw.find(": ");
            if (p != std::string::npos)
            {
                code_raw = raw.substr(0, p);
                detail = raw.substr(p + 2);
            }
            const std::string code = ToCode(code_raw);
            r["ok"] = false;
            if (!NonEmptyString(r, "error"))
                r["error"] = code;
            else
                r["error"] = ToCode(r["error"].get<std::string>());
            if (!NonEmptyString(r, "message"))
            {
                std::string msg;
                if (code == "unknown_capability")
                    msg = "Unknown capability: " + capability;
                else if (code == "missing_required_param")
                    msg = "Missing required parameter" + (detail.empty() ? "" : ": " + detail);
                else
                {
                    msg = Humanize(code);
                    if (!detail.empty())
                        msg += ": " + detail;
                }
                r["message"] = msg;
            }
        }

        inline Json Failure(const std::string &code, const std::string &message)
        {
            return Json{{"ok", false}, {"error", ToCode(code)}, {"message", message}};
        }

        // A result with no error: make sure it says ok. ok=false without a code gets a generic one.
        inline void NormalizeSuccess(Json &r)
        {
            auto ok = r.find("ok");
            if (ok == r.end())
            {
                r["ok"] = true;
                return;
            }
            if (!ok->is_boolean())
            {
                r = Failure("device_error", "The plugin returned a result whose ok is not true or false");
                return;
            }
            if (!ok->get<bool>())
            {
                if (!NonEmptyString(r, "error"))
                    r["error"] = "failed";
                else
                    r["error"] = ToCode(r["error"].get<std::string>());
                // Every failure carries a message: spell the code out when the plugin gave none.
                if (!NonEmptyString(r, "message"))
                    r["message"] = Humanize(r["error"].get<std::string>());
            }
        }

        // The limits of the ABI header: a result over them is refused instead of being cut.
        inline bool OverLimits(const Json &value, const std::vector<Blob> &blobs, Json &failure)
        {
            if (blobs.size() > PAI_MAX_BLOBS_PER_RESULT)
            {
                failure = Failure("blob_too_large", "A result may carry at most " + std::to_string(PAI_MAX_BLOBS_PER_RESULT) + " blobs");
                return true;
            }
            size_t total = 0;
            for (const auto &b : blobs)
            {
                total += b.data.size();
                if (b.data.size() > PAI_MAX_BLOB_BYTES || total > PAI_MAX_RESULT_BLOB_BYTES)
                {
                    failure = Failure("blob_too_large", "The data is bigger than the " + std::to_string(PAI_MAX_BLOB_BYTES / (1024 * 1024)) + " MiB a result may carry");
                    return true;
                }
            }
            if (Dump(value).size() > PAI_MAX_RESULT_JSON_BYTES)
            {
                failure = Failure("result_too_large", "The result is bigger than the " + std::to_string(PAI_MAX_RESULT_JSON_BYTES / (1024 * 1024)) + " MiB a result may carry");
                return true;
            }
            return false;
        }

        // Every {"$blob": name} in the result must name an attached blob (a dangling reference is a plugin bug).
        inline bool DanglingBlob(const Json &j, const std::vector<Blob> &blobs)
        {
            if (j.is_object())
            {
                auto it = j.find("$blob");
                if (j.size() == 1 && it != j.end() && it->is_string())
                {
                    for (const auto &b : blobs)
                        if (b.name == it->get<std::string>())
                            return false;
                    return true;
                }
            }
            if (j.is_structured())
                for (const auto &e : j)
                    if (DanglingBlob(e, blobs))
                        return true;
            return false;
        }

        inline int Fill(Json result, std::vector<Blob> blobs, int rc, pai_result_t *out)
        {
            Json bad;
            if (rc == 0 && DanglingBlob(result, blobs))
            {
                result = Failure("device_error", "The result refers to a blob that was not attached");
                blobs.clear();
                rc = 1;
            }
            else if (OverLimits(result, blobs, bad))
            {
                result = bad;
                blobs.clear();
                rc = 1;
            }
            ToAbi(result, blobs, out);
            return rc;
        }

        inline int Invoke(const char *capability, const char *params_json, pai_result_t *out)
        {
            out->json = nullptr;
            out->blobs = nullptr;
            out->blob_count = 0;
            const std::string cap = capability ? capability : "";
            try
            {
                auto *d = desc_ref();
                if (!d || !d->dispatch)
                    return Fill(Failure("plugin_not_initialized", "The plugin is not ready"), {}, 1, out);

                Json params = Json::parse(params_json && *params_json ? params_json : "{}", nullptr, false);
                if (params.is_discarded() || !params.is_object())
                    return Fill(Failure("bad_parameter", "The parameters must be one JSON object"), {}, 1, out);

                std::vector<Blob> blobs;
                blob_sink() = &blobs;
                struct Reset
                {
                    ~Reset() { blob_sink() = nullptr; }
                } reset;

                try
                {
                    std::string error;
                    Json result = d->dispatch(cap, params, error);
                    if (!result.is_object())
                    {
                        if (error.empty())
                            return Fill(Failure("device_error", "The plugin did not return a result object"), {}, 1, out);
                        result = Json::object();
                    }
                    if (!error.empty())
                    {
                        // Failure: rc=1 and the full normalized object ({ok:false, error, message, ...extras}).
                        NormalizeFailure(result, error, cap);
                        return Fill(std::move(result), {}, 1, out);
                    }
                    NormalizeSuccess(result);
                    const int rc = result["ok"].get<bool>() ? 0 : 1;
                    if (rc != 0)
                        blobs.clear();
                    return Fill(std::move(result), std::move(blobs), rc, out);
                }
                catch (const BadParameter &e)
                {
                    return Fill(Failure("bad_parameter", e.what()), {}, 1, out);
                }
                catch (const Json::type_error &e)
                {
                    return Fill(Failure("bad_parameter", e.what()), {}, 1, out);
                }
                catch (const Json::exception &e)
                {
                    return Fill(Failure("device_error", e.what()), {}, 1, out);
                }
                catch (const std::exception &e)
                {
                    return Fill(Failure("device_error", e.what()), {}, 1, out);
                }
                catch (...)
                {
                    return Fill(Failure("device_error", "The plugin failed unexpectedly"), {}, 1, out);
                }
            }
            catch (...)
            {
                // Out of memory while building the answer: hand back a fixed, allocation-light failure.
                FreeResult(out);
                static const char kFixed[] = "{\"ok\":false,\"error\":\"device_error\",\"message\":\"Out of memory\"}";
                out->json = static_cast<char *>(std::malloc(sizeof kFixed));
                if (out->json)
                    std::memcpy(out->json, kFixed, sizeof kFixed);
                return 1;
            }
        }

        inline int RequestPermissions(const char **, size_t, pai_result_t *out)
        {
            return Fill(Json{{"ok", true}}, {}, 0, out);
        }

        inline pai_plugin_module_t g_module = {
            PAI_PLUGIN_ABI_VERSION,
            &Name,
            &Capabilities,
            &Permissions,
            &Invoke,
            &RequestPermissions,
            &FreeResult,
        };

    } // namespace detail
} // namespace pai::plugin

#if defined(_WIN32)
#define PAI_EXPORT __declspec(dllexport)
#else
#define PAI_EXPORT __attribute__((visibility("default"))) __attribute__((used))
#endif

// Usage in each plugin, in exactly ONE translation unit (the macro defines the three exported C symbols; a plugin with
// several source files includes this header everywhere but registers once):
//   PAI_PLUGIN_REGISTER("pai.shell", ({"shell.exec"}), ({"process"}), &DispatchShell)
#define PAI_PLUGIN_REGISTER(NAME, CAPS, PERMS, DISPATCH) \
    extern "C" PAI_EXPORT int pai_plugin_abi_version(void) { return PAI_PLUGIN_ABI_VERSION; } \
    extern "C" PAI_EXPORT pai_plugin_module_t *pai_plugin_module_create(void) { return &pai::plugin::detail::g_module; } \
    extern "C" PAI_EXPORT void pai_plugin_module_destroy(pai_plugin_module_t *) {} \
    namespace                                            \
    {                                                    \
        struct AutoRegistrar                             \
        {                                                \
            AutoRegistrar()                              \
            {                                            \
                static pai::plugin::Descriptor d{        \
                    NAME,                                \
                    std::vector<const char *>            \
                        CAPS,                            \
                    std::vector<const char *>            \
                        PERMS,                           \
                    DISPATCH,                            \
                };                                       \
                pai::plugin::detail::desc_ref() = &d;    \
            }                                            \
        } g_auto_registrar;                              \
    }
