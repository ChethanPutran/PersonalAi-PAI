// linux/runner/agent/plugins/plugin_manager.h
#pragma once

#include <map>
#include <string>
#include <vector>

#include "native_module_registry.h"
#include "../permissions/permission_manager.h"

namespace pai::agent {

class PluginManager {
 public:
  PluginManager(NativeModuleRegistry* registry, PermissionManager* permissions)
      : registry_(registry), permissions_(permissions) {}

  /// Typed JSON in, typed JSON out (plugin C ABI v2). Never throws: a failure is {"ok": false, "error", "message"}.
  Json Invoke(
      const std::string& native_module,
      const std::string& capability,
      const Json& params);

private:
  NativeModuleRegistry* registry_;
  PermissionManager* permissions_;
};

}  // namespace pai::agent