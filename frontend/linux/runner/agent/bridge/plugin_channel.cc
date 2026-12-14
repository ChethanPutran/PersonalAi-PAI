#include "plugin_channel.h"

#include <cstring>

#include "../plugins/dynamic_loader.h"

namespace pai::agent
{
  namespace
  {

    std::string GetStr(FlValue *v)
    {
      if (v == nullptr)
        return {};
      if (fl_value_get_type(v) != FL_VALUE_TYPE_STRING)
        return {};
      const gchar *s = fl_value_get_string(v);
      return s ? std::string(s) : std::string();
    }

    std::vector<std::string> GetStrList(FlValue *v)
    {
      std::vector<std::string> out;
      if (v == nullptr || fl_value_get_type(v) != FL_VALUE_TYPE_LIST)
        return out;
      const size_t n = fl_value_get_length(v);
      out.reserve(n);
      for (size_t i = 0; i < n; ++i)
      {
        out.push_back(GetStr(fl_value_get_list_value(v, i)));
      }
      return out;
    }

    // FlValue -> JSON with the types kept (plugin C ABI v2: a number stays a number, a flag a flag, a list a list).
    // Bytes have no JSON form (binary data comes from plugins as blobs, never from the app as a parameter): they are dropped.
    Json FlToJson(FlValue *v)
    {
      if (v == nullptr)
        return nullptr;
      switch (fl_value_get_type(v))
      {
      case FL_VALUE_TYPE_NULL:
        return nullptr;
      case FL_VALUE_TYPE_BOOL:
        return fl_value_get_bool(v);
      case FL_VALUE_TYPE_INT:
        return static_cast<int64_t>(fl_value_get_int(v));
      case FL_VALUE_TYPE_FLOAT:
        return fl_value_get_float(v);
      case FL_VALUE_TYPE_STRING:
      {
        const gchar *s = fl_value_get_string(v);
        return std::string(s ? s : "");
      }
      case FL_VALUE_TYPE_LIST:
      {
        Json out = Json::array();
        const size_t n = fl_value_get_length(v);
        for (size_t i = 0; i < n; ++i)
          out.push_back(FlToJson(fl_value_get_list_value(v, i)));
        return out;
      }
      case FL_VALUE_TYPE_MAP:
      {
        Json out = Json::object();
        const size_t n = fl_value_get_length(v);
        for (size_t i = 0; i < n; ++i)
        {
          FlValue *k = fl_value_get_map_key(v, i);
          if (fl_value_get_type(k) == FL_VALUE_TYPE_STRING)
            out[fl_value_get_string(k)] = FlToJson(fl_value_get_map_value(v, i));
        }
        return out;
      }
      default:
        return nullptr;
      }
    }

    // JSON -> FlValue with the types kept (the app reads real bools, ints, doubles, lists and maps).
    FlValue *JsonToFl(const Json &j)
    {
      if (j.is_null())
        return fl_value_new_null();
      if (j.is_boolean())
        return fl_value_new_bool(j.get<bool>());
      if (j.is_number_integer())
        return fl_value_new_int(j.get<int64_t>());
      if (j.is_number_float())
        return fl_value_new_float(j.get<double>());
      if (j.is_string())
        return fl_value_new_string(j.get<std::string>().c_str());
      if (j.is_array())
      {
        FlValue *list = fl_value_new_list();
        for (const auto &e : j)
          fl_value_append_take(list, JsonToFl(e));
        return list;
      }
      FlValue *map = fl_value_new_map();
      for (auto it = j.begin(); it != j.end(); ++it)
        fl_value_set_string_take(map, it.key().c_str(), JsonToFl(it.value()));
      return map;
    }

    void ReplyJson(FlMethodCall *call, const Json &j)
    {
      FlValue *v = JsonToFl(j);
      g_autoptr(FlMethodResponse) resp =
          FL_METHOD_RESPONSE(fl_method_success_response_new(v));
      fl_method_call_respond(call, resp, nullptr);
      fl_value_unref(v);
    }

    FlValue *ToFlMap(const std::map<std::string, std::string> &m)
    {
      FlValue *out = fl_value_new_map();
      for (const auto &[k, v] : m)
      {
        // "ok" is a boolean in the Dart API (matches Android's mapOf("ok" to true)).
        // Without this, `result['ok'] != true` on the Dart side is always true
        // → every Linux install takes the rollback path.
        FlValue *fv;
        if (k == "ok" && (v == "true" || v == "false"))
        {
          fv = fl_value_new_bool(v == "true");
        }
        else if ((k == "granted" || k == "denied" || k == "capabilities" || k == "permissions" || k == "pending") && !v.empty())
        {
          FlValue *list = fl_value_new_list();
          size_t start = 0;
          while (start <= v.size())
          {
            auto end = v.find(',', start);
            if (end == std::string::npos)
              end = v.size();
            fl_value_append_take(list, fl_value_new_string(v.substr(start, end - start).c_str()));
            if (end == v.size())
              break;
            start = end + 1;
          }
          fv = list;
        }
        else
        {
          fv = fl_value_new_string(v.c_str());
        }
        fl_value_set_string_take(out, k.c_str(), fv);
      }
      return out;
    }

    void ReplyMap(FlMethodCall *call, const std::map<std::string, std::string> &m)
    {
      FlValue *v = ToFlMap(m);
      g_autoptr(FlMethodResponse) resp =
          FL_METHOD_RESPONSE(fl_method_success_response_new(v));
      fl_method_call_respond(call, resp, nullptr);
      fl_value_unref(v);
    }

    void ReplyBool(FlMethodCall *call, bool b)
    {
      g_autoptr(FlMethodResponse) resp =
          FL_METHOD_RESPONSE(fl_method_success_response_new(fl_value_new_bool(b)));
      fl_method_call_respond(call, resp, nullptr);
    }

    void ReplyError(FlMethodCall *call, const char *code, const char *msg)
    {
      g_autoptr(FlMethodResponse) resp =
          FL_METHOD_RESPONSE(fl_method_error_response_new(code, msg, nullptr));
      fl_method_call_respond(call, resp, nullptr);
    }

    void ReplyVoid(FlMethodCall *call)
    {
      g_autoptr(FlMethodResponse) resp =
          FL_METHOD_RESPONSE(fl_method_success_response_new(nullptr));
      fl_method_call_respond(call, resp, nullptr);
    }

    std::string JoinList(const std::vector<std::string> &v)
    {
      std::string s;
      for (size_t i = 0; i < v.size(); ++i)
      {
        if (i)
          s += ",";
        s += v[i];
      }
      return s;
    }

    void MethodCallHandler(FlMethodChannel * /*channel*/,
                           FlMethodCall *call,
                           gpointer user_data)
    {
      auto *self = static_cast<PluginChannel *>(user_data);
      const gchar *method = fl_method_call_get_name(call);
      FlValue *args = fl_method_call_get_args(call);

      if (std::strcmp(method, "listModules") == 0)
      {
        FlValue *out = fl_value_new_list();
        for (const auto &n : self->registry.List())
        {
          fl_value_append_take(out, fl_value_new_string(n.c_str()));
        }
        g_autoptr(FlMethodResponse) resp =
            FL_METHOD_RESPONSE(fl_method_success_response_new(out));
        fl_method_call_respond(call, resp, nullptr);
        fl_value_unref(out);
        return;
      }

      if (std::strcmp(method, "isModuleAvailable") == 0)
      {
        std::string name;
        if (args && fl_value_get_type(args) == FL_VALUE_TYPE_MAP)
        {
          name = GetStr(fl_value_lookup_string(args, "nativeModule"));
        }
        ReplyBool(call, self->registry.Contains(name));
        return;
      }

      if (std::strcmp(method, "loadNativeModule") == 0)
      {
        std::string path, name;
       std::vector<std::string> requested;
        if (args && fl_value_get_type(args) == FL_VALUE_TYPE_MAP)
        {
          name = GetStr(fl_value_lookup_string(args, "nativeModule"));
          path = GetStr(fl_value_lookup_string(args, "artifactPath"));
          requested = GetStrList(fl_value_lookup_string(args, "permissions"));
        }

        if (name.empty() || path.empty())
        {
          ReplyError(call, "INVALID_ARGS",
                     "nativeModule and artifactPath are required");
          return;
        }

        // 1. Load the .so
        std::shared_ptr<PluginModule> mod;
        try
        {
          mod = DynamicLoader::Load(path, &self->blobs);
        }
        catch (const std::exception &e)
        {
          // "abi_unsupported: <plain message>" (a library built for another plugin ABI) keeps its own code.
          const std::string what = e.what();
          const std::string abi = "abi_unsupported: ";
          if (what.rfind(abi, 0) == 0)
          {
            ReplyMap(call, {
                               {"ok", "false"},
                               {"error", "abi_unsupported"},
                               {"message", what.substr(abi.size())},
                           });
            return;
          }
          ReplyMap(call, {
                             {"ok", "false"},
                             {"error", "load_failed"},
                             {"message", what},
                         });
          return;
        }

         // 2. Permissions to check: prefer the manifest list sent from Dart.
        //    Only fall back to whatever the .so declares if the manifest
        //    was empty — otherwise a plugin that forgets to implement
        //    Permissions() silently bypasses the consent dialog.
        const auto plugin_declared = mod->Permissions();
        const auto to_check = requested.empty() ? plugin_declared : requested;
         const auto perm_result = self->permissions.Request(name, to_check);

        if (perm_result.at("ok") != "true")
        {
          auto it = perm_result.find("pending");
          if (it != perm_result.end() && !it->second.empty())
          {
            ReplyMap(call, {
                               {"ok", "false"},
                               {"error", "permissions_pending"},
                               {"name", mod->Name()},
                               {"pending", it->second},
                           });
            return;
          }
                    ReplyMap(call, {
                             {"ok", "false"},
                             {"error", "permissions_denied"},
                             {"name", mod->Name()},
                             {"permissions", JoinList(to_check)},
                             {"denied", perm_result.at("denied")},
                         });
          return;
          return;
        }

        // 4. Success — register and report
        const std::string self_name = mod->Name();
        const std::string registered_name = self_name.empty() ? name : self_name;

        if (!self->registry.Register(registered_name, std::move(mod)))
        {
          // Duplicate key — likely a re-load of an already-registered plugin.
          // Report failure so Dart rolls back rather than silently keeping
          // the stale module.
          ReplyMap(call, {
                             {"ok", "false"},
                             {"error", "already_registered"},
                             {"name", registered_name},
                         });
          return;
        }

        auto registered = self->registry.Get(registered_name);
        if (!registered)
        {
          ReplyMap(call, {
                             {"ok", "false"},
                             {"error", "registration_lost"},
                             {"name", registered_name},
                         });
          return;
        }

        ReplyMap(call, {
                           {"ok", "true"},
                           {"name", registered_name},
                           {"capabilities", JoinList(registered->Capabilities())},
                           {"permissions", perm_result.at("granted")},
                       });
        return;
      }
      if (std::strcmp(method, "debugRegistry") == 0)
      {
        ReplyMap(call, self->registry.DebugKeys());
        return;
      }

      if (std::strcmp(method, "unloadNativeModule") == 0)
      {
        std::string name;
        if (args && fl_value_get_type(args) == FL_VALUE_TYPE_MAP)
        {
          name = GetStr(fl_value_lookup_string(args, "nativeModule"));
        }
        self->registry.Unregister(name);
        ReplyVoid(call);
        return;
      }

      if (std::strcmp(method, "invoke") == 0)
      {
        std::string module, capability;
        Json params = Json::object();
        if (args && fl_value_get_type(args) == FL_VALUE_TYPE_MAP)
        {
          module = GetStr(fl_value_lookup_string(args, "nativeModule"));
          capability = GetStr(fl_value_lookup_string(args, "capability"));
          Json p = FlToJson(fl_value_lookup_string(args, "parameters"));
          if (p.is_object())
            params = std::move(p);
        }
        ReplyJson(call, self->manager.Invoke(module, capability, params));
        return;
      }

      if (std::strcmp(method, "requestPermissions") == 0)
      {
        std::vector<std::string> perms;
        std::string plugin; // decisions are per plugin (its native module name)
        if (args && fl_value_get_type(args) == FL_VALUE_TYPE_MAP)
        {
          perms = GetStrList(fl_value_lookup_string(args, "permissions"));
          plugin = GetStr(fl_value_lookup_string(args, "nativeModule"));
        }
        ReplyMap(call, self->permissions.Request(plugin, perms));
        return;
      }

      if (std::strcmp(method, "permissionStatus") == 0)
      {
        // Read-only (no prompt): {"nativeModule": "...", "permissions": [...]} -> {perm: "granted"|"denied"|"pending"}.
        std::vector<std::string> perms;
        std::string plugin;
        if (args && fl_value_get_type(args) == FL_VALUE_TYPE_MAP)
        {
          perms = GetStrList(fl_value_lookup_string(args, "permissions"));
          plugin = GetStr(fl_value_lookup_string(args, "nativeModule"));
        }
        ReplyMap(call, self->permissions.PermissionStatus(plugin, perms));
        return;
      }

      if (std::strcmp(method, "grantPermissions") == 0)
      {
        std::vector<std::string> perms;
        std::string plugin;
        if (args && fl_value_get_type(args) == FL_VALUE_TYPE_MAP)
        {
          perms = GetStrList(fl_value_lookup_string(args, "permissions"));
          plugin = GetStr(fl_value_lookup_string(args, "nativeModule"));
        }
        if (plugin.empty())
        {
          ReplyError(call, "INVALID_ARGS", "nativeModule is required: permissions are granted per plugin");
          return;
        }
        self->permissions.SetDecisions(plugin, perms, /*allow=*/true);
        self->permissions.ApplyEnvBridges(); // PAI_SCREEN_CONSENT=1 now set
        ReplyMap(call, {{"ok", "true"}, {"granted", JoinList(perms)}});
        return;
      }

      if (std::strcmp(method, "denyPermissions") == 0)
      {
        std::vector<std::string> perms;
        std::string plugin;
        if (args && fl_value_get_type(args) == FL_VALUE_TYPE_MAP)
        {
          perms = GetStrList(fl_value_lookup_string(args, "permissions"));
          plugin = GetStr(fl_value_lookup_string(args, "nativeModule"));
        }
        if (plugin.empty())
        {
          ReplyError(call, "INVALID_ARGS", "nativeModule is required: permissions are denied per plugin");
          return;
        }
        self->permissions.SetDecisions(plugin, perms, /*allow=*/false);
        self->permissions.ApplyEnvBridges(); // a revoke clears PAI_*_CONSENT immediately
        ReplyMap(call, {{"ok", "true"}, {"denied", JoinList(perms)}});
        return;
      }

      if (std::strcmp(method, "forgetPermissions") == 0)
      {
        // Uninstall: drop everything decided for this plugin so a reinstall asks again.
        std::string plugin;
        if (args && fl_value_get_type(args) == FL_VALUE_TYPE_MAP)
        {
          plugin = GetStr(fl_value_lookup_string(args, "nativeModule"));
        }
        if (plugin.empty())
        {
          ReplyError(call, "INVALID_ARGS", "nativeModule is required");
          return;
        }
        self->permissions.Forget(plugin);
        ReplyMap(call, {{"ok", "true"}, {"forgotten", plugin}});
        return;
      }

      g_autoptr(FlMethodResponse) resp =
          FL_METHOD_RESPONSE(fl_method_not_implemented_response_new());
      fl_method_call_respond(call, resp, nullptr);
    }

  } // namespace

  namespace
  {
    // <user data dir>/<application id>/blobs, e.g. ~/.local/share/com.example.pai_mobile/blobs
    std::string DefaultBlobRoot()
    {
      return std::string(g_get_user_data_dir()) + "/" + APPLICATION_ID + "/blobs";
    }
  } // namespace

  PluginChannel::PluginChannel(FlBinaryMessenger *messenger) : blobs(DefaultBlobRoot())
  {
    g_autoptr(FlStandardMethodCodec) codec = fl_standard_method_codec_new();
    channel_ = fl_method_channel_new(
        messenger, "pai/plugin_runtime", FL_METHOD_CODEC(codec));
    fl_method_channel_set_method_call_handler(
        channel_, MethodCallHandler, this, nullptr);

        // Reflect persisted "allow" decisions into env vars that plugins gate
  // on directly (PAI_SCREEN_CONSENT, etc.). Without this, a user who
  // granted last session would see the C++ gate pass on next launch but
  // the plugin's own consent gate fail — "sometimes works" bug.
  permissions.ApplyEnvBridges();
  }

} // namespace pai::agent