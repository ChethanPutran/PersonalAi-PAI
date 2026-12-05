#pragma once
#include "pai_plugin_abi.h"

#include <cctype>
#include <cstdlib>
#include <cstring>
#include <map>
#include <new>
#include <string>
#include <vector>

namespace pai::plugin
{

    using ResultMap = std::map<std::string, std::string>;
    using DispatchFn = ResultMap (*)(
        const std::string &capability,
        const ResultMap &params,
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

        inline char *Dup(const std::string &s)
        {
            char *p = static_cast<char *>(std::malloc(s.size() + 1));
            if (!p)
                throw std::bad_alloc();
            std::memcpy(p, s.c_str(), s.size() + 1);
            return p;
        }

        inline void FreeKvList(pai_kv_list_t *list)
        {
            if (!list || !list->items)
                return;
            for (size_t i = 0; i < list->count; ++i)
            {
                std::free(const_cast<char *>(list->items[i].key));
                std::free(const_cast<char *>(list->items[i].value));
            }
            std::free(const_cast<pai_kv_t *>(list->items));
            list->items = nullptr;
            list->count = 0;
        }

        inline void FreeString(char *s) { std::free(s); }

        inline ResultMap ParamsFromAbi(const pai_kv_list_t *params)
        {
            ResultMap out;
            if (!params || !params->items)
                return out;
            for (size_t i = 0; i < params->count; ++i)
            {
                out[params->items[i].key ? params->items[i].key : ""] =
                    params->items[i].value ? params->items[i].value : "";
            }
            return out;
        }

        inline void ResultToAbi(const ResultMap& m, pai_kv_list_t* out) {
            out->items = nullptr;
            out->count = 0;
            if (m.empty()) return;

            // calloc so unfilled entries have null key/value (free() handles null).
            // Assign to *out immediately so FreeKvList can clean up if Dup throws.
            auto* items = static_cast<pai_kv_t*>(
                std::calloc(m.size(), sizeof(pai_kv_t)));
            if (!items) throw std::bad_alloc();
            out->items = items;
            out->count = m.size();

            size_t i = 0;
            for (const auto& [k, v] : m) {
                items[i].key = Dup(k);
                items[i].value = Dup(v);
                ++i;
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
        // Every result carries "ok" ("true"/"false"); every failure carries a snake_case "error" code and a
        // human "message". Plugins only have to set `error` (e.g. "missing_required_param: content") and may
        // return a richer map; this makes the shape uniform for all of them in ONE place.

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

        // `raw` is what the plugin put in `error`: "code" or "code: detail".
        inline void NormalizeFailure(ResultMap &r, const std::string &raw, const std::string &capability)
        {
            std::string code_raw = raw, detail;
            auto p = raw.find(": ");
            if (p != std::string::npos)
            {
                code_raw = raw.substr(0, p);
                detail = raw.substr(p + 2);
            }
            const std::string code = ToCode(code_raw);
            r["ok"] = "false";
            auto it = r.find("error");
            if (it == r.end() || it->second.empty())
                r["error"] = code;
            else
                it->second = ToCode(it->second);
            auto m = r.find("message");
            if (m == r.end() || m->second.empty())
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

        inline ResultMap Failure(const std::string &code, const std::string &message)
        {
            return {{"ok", "false"}, {"error", ToCode(code)}, {"message", message}};
        }

        // A result with no error: make sure it says "ok". ok=false without an error code gets a generic one.
        inline void NormalizeSuccess(ResultMap &r)
        {
            auto ok = r.find("ok");
            if (ok == r.end())
            {
                r["ok"] = "true";
                return;
            }
            if (ok->second == "false" && (!r.count("error") || r["error"].empty()))
            {
                r["error"] = "failed";
                if (!r.count("message") || r["message"].empty())
                    r["message"] = "The action did not succeed";
            }
            else if (ok->second == "false")
                r["error"] = ToCode(r["error"]);
        }

        inline int Invoke(
            const char* capability,
            const pai_kv_list_t* params,
            pai_kv_list_t* out,
            char** err) {
            out->items = nullptr;
            out->count = 0;
            const std::string cap = capability ? capability : "";

            auto* d = desc_ref();
            if (!d || !d->dispatch) {
                ResultToAbi(Failure("plugin_not_initialized", "The plugin is not ready"), out);
                if (err) *err = Dup("plugin_not_initialized");
                return 1;
            }
            try {
                std::string error;
                auto result = d->dispatch(cap, ParamsFromAbi(params), error);

                if (!error.empty()) {
                    // Failure: rc=1 + the code in `err`, and the full normalized map in `out`
                    // ({ok:false, error, message, ...whatever the plugin added: hint, exit_code, ...}).
                    NormalizeFailure(result, error, cap);
                    ResultToAbi(result, out);
                    if (err) *err = Dup(result["error"]);
                    return 1;
                }
                NormalizeSuccess(result);
                ResultToAbi(result, out);
                return 0;
            } catch (const std::exception& e) {
                FreeKvList(out);
                ResultToAbi(Failure("device_error", e.what()), out);
                if (err) *err = Dup("device_error");
                return 1;
            }
        }

        inline int RequestPermissions(
            const char **, size_t, pai_kv_list_t *out, char **)
        {
            out->items = nullptr;
            out->count = 0;
            return 0;
        }

        inline pai_plugin_module_t g_module = {
            PAI_PLUGIN_ABI_VERSION,
            &Name,
            &Capabilities,
            &Permissions,
            &Invoke,
            &RequestPermissions,
            &FreeKvList,
            &FreeString,
        };

    } // namespace detail
} // namespace pai::plugin

#if defined(_WIN32)
#define PAI_EXPORT __declspec(dllexport)
#else
#define PAI_EXPORT __attribute__((visibility("default"))) __attribute__((used))
#endif

extern "C" PAI_EXPORT pai_plugin_module_t *pai_plugin_module_create(void)
{
    return &pai::plugin::detail::g_module;
}

extern "C" PAI_EXPORT void pai_plugin_module_destroy(pai_plugin_module_t *) {}

// Usage in each plugin:
//   PAI_PLUGIN_REGISTER("pai.shell", ({"shell.exec"}), ({"process"}), &DispatchShell)
#define PAI_PLUGIN_REGISTER(NAME, CAPS, PERMS, DISPATCH) \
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
