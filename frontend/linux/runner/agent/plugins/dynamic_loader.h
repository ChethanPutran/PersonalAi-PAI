// linux/runner/agent/plugins/dynamic_loader.h
#pragma once

#include <dlfcn.h>

#include <memory>
#include <string>
#include "pai_plugin_abi.h"
#include "blob_store.h"
#include "plugin_module.h"

namespace pai::agent {

class DynamicLoader {
 public:
  struct Handle {
    void* dl = nullptr;
    pai_plugin_module_t* mod = nullptr;
    void (*destroy)(pai_plugin_module_t*) = nullptr;
    ~Handle();
  };

  /// Load a .so that exports pai_plugin_module_create/destroy.
  /// Throws std::runtime_error on any failure.
  /// [blobs] receives the binary results of the module's capabilities (stored as files, see BlobStore). Refuses a
  /// library that is not plugin C ABI 2 with the error text "abi_unsupported: ...".
  static std::shared_ptr<PluginModule> Load(const std::string& path, BlobStore* blobs);
};

}  // namespace pai::agent