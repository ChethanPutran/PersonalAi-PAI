// linux/runner/agent/plugins/plugin_module.h
#pragma once

#include <string>
#include <vector>

#include <nlohmann/json.hpp>

namespace pai::agent {

using Json = nlohmann::json;

class PluginModule {
 public:
  virtual ~PluginModule() = default;

  virtual std::string Name() const = 0;
  virtual std::vector<std::string> Capabilities() const = 0;
  virtual std::vector<std::string> Permissions() const = 0;

  /// Runs one capability (plugin C ABI v2, PAI-PLG-016): [params] is one JSON object, the result is one JSON object
  /// ({"ok": bool, ...}). Binary blobs the plugin returned are already stored as files and replaced in the result by
  /// descriptors {"blob", "mime_type", "size", "sha256", "path"}.
  virtual Json Invoke(const std::string& capability, const Json& params) = 0;
};

}  // namespace pai::agent
