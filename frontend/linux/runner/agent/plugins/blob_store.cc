// linux/runner/agent/plugins/blob_store.cc
#include "blob_store.h"

#include <glib.h>
#include <sys/stat.h>

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <map>
#include <random>
#include <regex>
#include <set>
#include <stdexcept>

#include "pai_plugin_abi.h"

namespace pai::agent {
namespace {

namespace fs = std::filesystem;
using nlohmann::json;

constexpr auto kMaxAge = std::chrono::hours(24);
constexpr std::uintmax_t kMaxStoreBytes = 256ull * 1024 * 1024;

std::string Extension(const std::string& mime) {
  static const std::map<std::string, std::string> k = {
      {"image/png", "png"},     {"image/jpeg", "jpg"}, {"image/webp", "webp"},      {"image/gif", "gif"},
      {"audio/wav", "wav"},     {"audio/mpeg", "mp3"}, {"video/mp4", "mp4"},        {"text/plain", "txt"},
      {"application/json", "json"}, {"application/pdf", "pdf"}};
  auto it = k.find(mime);
  return it == k.end() ? "bin" : it->second;
}

std::string RandomHex(size_t bytes) {
  std::random_device rd;
  std::string out;
  char buf[3];
  for (size_t i = 0; i < bytes; ++i) {
    std::snprintf(buf, sizeof buf, "%02x", rd() & 0xFF);
    out += buf;
  }
  return out;
}

// Replaces {"$blob": name} everywhere; a name without a descriptor is a plugin bug.
json Replace(const json& v, const std::map<std::string, json>& d) {
  if (v.is_object()) {
    if (v.size() == 1 && v.contains("$blob") && v["$blob"].is_string()) {
      auto it = d.find(v["$blob"].get<std::string>());
      if (it == d.end())
        throw std::runtime_error("device_error: The result refers to a blob that was not attached");
      return it->second;
    }
    json out = json::object();
    for (auto it = v.begin(); it != v.end(); ++it) out[it.key()] = Replace(it.value(), d);
    return out;
  }
  if (v.is_array()) {
    json out = json::array();
    for (const auto& e : v) out.push_back(Replace(e, d));
    return out;
  }
  return v;
}

}  // namespace

BlobStore::BlobStore(std::string root) : root_(std::move(root)) {
  std::error_code ec;
  fs::create_directories(root_, ec);
  ::chmod(root_.c_str(), 0700);
}

void BlobStore::Prune() const {
  std::error_code ec;
  struct Item { fs::file_time_type t; std::uintmax_t size; fs::path p; };
  std::vector<Item> items;
  const auto now = fs::file_time_type::clock::now();
  for (const auto& e : fs::directory_iterator(root_, ec)) {
    const auto name = e.path().filename().string();
    if (name.rfind("blob_", 0) != 0) continue;
    const auto t = e.last_write_time(ec);
    if (ec) continue;
    if (now - t > kMaxAge) {
      fs::remove(e.path(), ec);
      continue;
    }
    items.push_back({t, e.file_size(ec), e.path()});
  }
  std::uintmax_t total = 0;
  for (const auto& i : items) total += i.size;
  std::sort(items.begin(), items.end(), [](const Item& a, const Item& b) { return a.t < b.t; });
  for (const auto& i : items) {
    if (total <= kMaxStoreBytes) break;
    fs::remove(i.p, ec);
    total -= i.size;
  }
}

json BlobStore::Attach(json result, const std::vector<RawBlob>& blobs) {
  if (blobs.size() > PAI_MAX_BLOBS_PER_RESULT)
    throw std::runtime_error("blob_too_large: A result may carry at most 4 blobs");
  static const std::regex name_re("[a-z0-9_]{1,32}");
  static const std::regex mime_re("[a-z0-9][a-z0-9.+-]{0,60}/[a-z0-9][a-z0-9.+-]{0,60}");
  std::set<std::string> seen;
  size_t total = 0;
  for (const auto& b : blobs) {
    total += b.data.size();
    if (b.data.size() > PAI_MAX_BLOB_BYTES || total > PAI_MAX_RESULT_BLOB_BYTES)
      throw std::runtime_error("blob_too_large: The data is bigger than the 8 MiB a result may carry");
    if (!std::regex_match(b.name, name_re) || !seen.insert(b.name).second)
      throw std::runtime_error("device_error: The plugin returned a bad or repeated blob name");
  }
  if (blobs.empty()) return Replace(result, {});

  Prune();
  std::map<std::string, json> descriptors;
  for (const auto& b : blobs) {
    std::string mime = b.mime_type;
    std::transform(mime.begin(), mime.end(), mime.begin(), [](unsigned char c) { return std::tolower(c); });
    if (!std::regex_match(mime, mime_re)) mime = "application/octet-stream";
    const std::string path = root_ + "/blob_" + RandomHex(8) + "." + Extension(mime);
    {
      std::ofstream f(path, std::ios::binary | std::ios::trunc);
      f.write(reinterpret_cast<const char*>(b.data.data()), static_cast<std::streamsize>(b.data.size()));
      if (!f) throw std::runtime_error("device_error: Could not store the plugin's binary result");
    }
    ::chmod(path.c_str(), 0600);
    gchar* sum = g_compute_checksum_for_data(G_CHECKSUM_SHA256, b.data.data(), b.data.size());
    descriptors[b.name] = {{"blob", b.name}, {"mime_type", mime}, {"size", b.data.size()}, {"sha256", sum ? sum : ""}, {"path", path}};
    g_free(sum);
  }
  return Replace(result, descriptors);
}

}  // namespace pai::agent
