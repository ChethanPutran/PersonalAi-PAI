// linux/runner/agent/plugins/blob_store.h
// Where the binary results of native plugins go (C ABI v2, design PAI-PLG-016): private files in the app's blob folder.
#pragma once

#include <cstddef>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

namespace pai::agent {

/// One blob as the plugin returned it, already copied out of the plugin's memory.
struct RawBlob {
  std::string name;
  std::string mime_type;
  std::vector<unsigned char> data;
};

class BlobStore {
 public:
  /// [root] is created (0700). Files older than 24 h and anything over 256 MiB are removed on every Attach.
  explicit BlobStore(std::string root);

  /// Stores [blobs] and replaces every {"$blob": name} in [result] by its descriptor.
  /// Throws std::runtime_error("blob_too_large: ...") / ("device_error: ...") when the result breaks the blob rules.
  nlohmann::json Attach(nlohmann::json result, const std::vector<RawBlob>& blobs);

  const std::string& root() const { return root_; }

 private:
  void Prune() const;
  std::string root_;
};

}  // namespace pai::agent
