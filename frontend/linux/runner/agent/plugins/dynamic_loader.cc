// linux/runner/agent/plugins/dynamic_loader.cc
#include "dynamic_loader.h"

#include <stdexcept>
#include <vector>

#include "pai_plugin_abi.h"

namespace pai::agent {

DynamicLoader::Handle::~Handle() {
  if (mod && destroy) destroy(mod);
  if (dl) dlclose(dl);
}

namespace {

std::string AbiUnsupported(const std::string& found) {
  return "abi_unsupported: This plugin was built for an older plugin interface (" + found +
         "); this app only runs plugin ABI " + std::to_string(PAI_PLUGIN_ABI_VERSION) +
         ". Install a newer version of the plugin.";
}

Json Failure(const std::string& code, const std::string& message) {
  return Json{{"ok", false}, {"error", code}, {"message", message}};
}

class CAbiPluginModule : public PluginModule {
 public:
  CAbiPluginModule(std::shared_ptr<DynamicLoader::Handle> h, BlobStore* blobs)
      : h_(std::move(h)), blobs_(blobs) {}

  std::string Name() const override {
    const char* n = h_->mod->name();
    return n ? std::string(n) : std::string();
  }

  std::vector<std::string> Capabilities() const override {
    size_t n = 0;
    const char* const* caps = h_->mod->capabilities(&n);
    std::vector<std::string> out;
    out.reserve(n);
    for (size_t i = 0; i < n; ++i) {
      if (caps[i]) out.emplace_back(caps[i]);
    }
    return out;
  }

  std::vector<std::string> Permissions() const override {
    size_t n = 0;
    const char* const* ps = h_->mod->permissions(&n);
    std::vector<std::string> out;
    out.reserve(n);
    for (size_t i = 0; i < n; ++i) {
      if (ps[i]) out.emplace_back(ps[i]);
    }
    return out;
  }

  Json Invoke(const std::string& capability, const Json& params) override {
    const std::string in = params.is_object() ? params.dump(-1, ' ', false, Json::error_handler_t::replace) : "{}";
    pai_result_t out{};
    const int rc = h_->mod->invoke(capability.c_str(), in.c_str(), &out);

    // Copy everything out of the plugin's memory, then free it once (the plugin owns it).
    std::string raw = out.json ? out.json : "";
    std::vector<RawBlob> blobs;
    std::string refusal;
    size_t total = 0;
    for (size_t i = 0; out.blobs && i < out.blob_count; ++i) {
      const pai_blob_t& b = out.blobs[i];
      total += b.length;
      if (i >= PAI_MAX_BLOBS_PER_RESULT || b.length > PAI_MAX_BLOB_BYTES || total > PAI_MAX_RESULT_BLOB_BYTES) {
        refusal = "blob_too_large";
        break;
      }
      blobs.push_back({b.name ? b.name : "", b.mime_type ? b.mime_type : "",
                       std::vector<unsigned char>(b.data, b.data + b.length)});
    }
    h_->mod->free_result(&out);

    if (!refusal.empty()) return Failure(refusal, "The plugin returned more data than a result may carry");
    if (raw.size() > PAI_MAX_RESULT_JSON_BYTES)
      return Failure("result_too_large", "The plugin returned more data than a result may carry");
    Json result = Json::parse(raw, nullptr, false);
    if (result.is_discarded() || !result.is_object())
      return Failure("device_error", "The plugin did not return a result object");
    if (rc != 0 || result.value("ok", true) == false) {
      result["ok"] = false;
      return result;
    }
    if (blobs.empty() && !blobs_) return result;
    if (!blobs_) return Failure("device_error", "This device has no folder for binary plugin results");
    try {
      return blobs_->Attach(std::move(result), blobs);
    } catch (const std::runtime_error& e) {
      const std::string what = e.what();
      const auto colon = what.find(": ");
      return colon == std::string::npos ? Failure("device_error", what)
                                        : Failure(what.substr(0, colon), what.substr(colon + 2));
    }
  }

 private:
  std::shared_ptr<DynamicLoader::Handle> h_;
  BlobStore* blobs_;
};

}  // namespace

std::shared_ptr<PluginModule> DynamicLoader::Load(const std::string& path, BlobStore* blobs) {
  auto h = std::make_shared<DynamicLoader::Handle>();

  h->dl = dlopen(path.c_str(), RTLD_NOW | RTLD_LOCAL);
  if (!h->dl) {
    const char* e = dlerror();
    throw std::runtime_error(std::string("dlopen failed: ") + (e ? e : "unknown"));
  }

  // The version symbol comes FIRST: a library without it (every ABI 1 library) is never asked to create a module.
  auto version = reinterpret_cast<pai_plugin_abi_version_fn>(dlsym(h->dl, "pai_plugin_abi_version"));
  if (!version) {
    dlclose(h->dl);
    h->dl = nullptr;
    throw std::runtime_error(AbiUnsupported("ABI 1: no pai_plugin_abi_version"));
  }
  if (version() != PAI_PLUGIN_ABI_VERSION) {
    const std::string found = "ABI " + std::to_string(version());
    dlclose(h->dl);
    h->dl = nullptr;
    throw std::runtime_error(AbiUnsupported(found));
  }

  auto create = reinterpret_cast<pai_plugin_create_fn>(
      dlsym(h->dl, "pai_plugin_module_create"));
  h->destroy = reinterpret_cast<pai_plugin_destroy_fn>(
      dlsym(h->dl, "pai_plugin_module_destroy"));

  if (!create || !h->destroy) {
    dlclose(h->dl);
    h->dl = nullptr;
    throw std::runtime_error("plugin missing create/destroy symbols");
  }

  h->mod = create();
  if (!h->mod) {
    dlclose(h->dl);
    h->dl = nullptr;
    throw std::runtime_error("plugin create returned null");
  }

  if (h->mod->abi_version != PAI_PLUGIN_ABI_VERSION) {
    const std::string found = "ABI " + std::to_string(h->mod->abi_version);
    h->destroy(h->mod);
    h->mod = nullptr;
    dlclose(h->dl);
    h->dl = nullptr;
    throw std::runtime_error(AbiUnsupported(found));
  }

  return std::make_shared<CAbiPluginModule>(h, blobs);
}

}  // namespace pai::agent
