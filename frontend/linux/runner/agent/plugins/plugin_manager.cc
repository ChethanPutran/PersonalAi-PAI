// linux/runner/agent/plugins/plugin_manager.cc
#include "plugin_manager.h"

#include <algorithm>

namespace pai::agent {

Json PluginManager::Invoke(
    const std::string& native_module,
    const std::string& capability,
    const Json& params) {
  auto m = registry_->Get(native_module);
  if (!m) {
    return {{"ok", false}, {"error", "module_not_available"}, {"message", "The plugin is not loaded on this device"}};
  }

  auto caps = m->Capabilities();
  if (std::find(caps.begin(), caps.end(), capability) == caps.end()) {
    return {{"ok", false}, {"error", "capability_not_supported"}, {"message", "The plugin has no capability " + capability}};
  }

  // Re-check permissions right before invoking — cheap, and catches
  // the "user unplugged the camera between install and use" case.
  // Permissions are tracked per plugin (keyed by native module), never globally.
  const auto check = permissions_->Request(native_module, m->Permissions());
  if (check.at("ok") != "true") {
    // "denied" arrives as a comma separated list; the app reads a real list.
    Json denied = Json::array();
    std::string rest = check.at("denied");
    for (size_t start = 0; !rest.empty() && start <= rest.size();) {
      auto end = rest.find(',', start);
      if (end == std::string::npos) end = rest.size();
      denied.push_back(rest.substr(start, end - start));
      start = end + 1;
    }
    return {
        {"ok", false},
        {"error", "permission_not_granted"},
        {"message", "A permission this plugin needs was not granted on this device"},
        {"denied", denied},
    };
  }

  try {
    return m->Invoke(capability, params);
  } catch (const std::exception& e) {
    return {{"ok", false}, {"error", "device_error"}, {"message", e.what()}};
  }
}

}  // namespace pai::agent